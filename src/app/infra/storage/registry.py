from collections.abc import Collection, Iterable, Mapping
from datetime import date, datetime
from types import TracebackType
from typing import Final, Self, cast, final
from uuid import UUID, uuid4

from sqlalchemy import (
    ARRAY,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    delete,
    false,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload

from app.core.metrics import observe_database_operation
from app.infra.crypto import PasswordCipher
from app.infra.storage.models import Base
from app.services.consumers import DuplicateConsumerError
from app.services.errors import UnavailableError
from app.services.groups import DuplicateGroupError, DuplicatePortError, GroupNotFoundError
from app.services.models import (
    CheckError,
    CheckResult,
    CheckStatus,
    Consumer,
    Details,
    Endpoint,
    Group,
    GroupSummary,
    Identity,
    Proxy,
    ProxyFilter,
    Scheme,
)
from app.services.proxies import DuplicateProxyError

BACKEND: Final[str] = "postgres_orm"

MEMBERS: Final[Table] = Table(
    "proxy_group_members",
    Base.metadata,
    Column("proxy_id", ForeignKey("proxies.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "group_id",
        ForeignKey("proxy_groups.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    ),
)


class GroupRow(Base):
    """Map proxy groups."""

    __tablename__ = "proxy_groups"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    port: Mapped[int | None] = mapped_column(Integer, unique=True)
    sticky: Mapped[bool] = mapped_column(Boolean, server_default=false())


class ConsumerRow(Base):
    """Map consumers; deleting their group leaves them unassigned."""

    __tablename__ = "consumers"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(253), unique=True)
    group_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("proxy_groups.id", ondelete="SET NULL"),
        index=True,
    )
    per_instance: Mapped[bool] = mapped_column(Boolean, server_default=false())
    instances: Mapped[list[str]] = mapped_column(ARRAY(String(253)), server_default="{}")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProxyRow(Base):
    """Map proxies; the password column holds only ciphertext."""

    __tablename__ = "proxies"
    __table_args__ = (
        Index(
            "uq_proxies_identity",
            "scheme",
            "host",
            "port",
            "username",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    scheme: Mapped[str] = mapped_column(String(10))
    host: Mapped[str] = mapped_column(String(253))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str | None] = mapped_column(String(255))
    password_encrypted: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool]
    name: Mapped[str | None] = mapped_column(String(100))
    comment: Mapped[str | None] = mapped_column(String(500))
    country: Mapped[str | None] = mapped_column(String(2))
    provider: Mapped[str | None] = mapped_column(String(100))
    paid_until: Mapped[date | None] = mapped_column(Date)
    connection_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    external_ip: Mapped[str | None] = mapped_column(String(45))
    check_error: Mapped[str | None] = mapped_column(String(20))

    groups: Mapped[list[GroupRow]] = relationship(secondary=MEMBERS, order_by=GroupRow.name)


def to_group(row: GroupRow) -> Group:
    """Map a row to a service group."""
    return Group(id=row.id, slug=row.slug, name=row.name, port=row.port, sticky=row.sticky)


def group_conflict(exc: IntegrityError) -> DuplicateGroupError | DuplicatePortError:
    """Name the unique value that another group already has."""
    if "proxy_groups_port_key" in str(exc.orig):
        return DuplicatePortError()
    return DuplicateGroupError()


def to_consumer(row: ConsumerRow) -> Consumer:
    """Map a row to a service consumer."""
    return Consumer(
        id=row.id,
        name=row.name,
        group_id=row.group_id,
        per_instance=row.per_instance,
        instances=tuple(row.instances),
        last_seen_at=row.last_seen_at,
    )


def check_values(result: CheckResult) -> dict[str, object]:
    """Map a check result to column values."""
    return {
        "status": result.status,
        "checked_at": result.checked_at,
        "latency_ms": result.latency_ms,
        "external_ip": result.external_ip,
        "check_error": result.error,
    }


def like_pattern(text: str) -> str:
    """Build a substring pattern in which wildcards match literally."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@final
class PostgresProxyRepository:
    """Persist proxies through a SQLAlchemy session and encrypt their passwords."""

    def __init__(self, session: AsyncSession, cipher: PasswordCipher) -> None:
        self._session = session
        self._cipher = cipher

    def _to_proxy(self, row: ProxyRow) -> Proxy:
        token = row.password_encrypted
        return Proxy(
            id=row.id,
            endpoint=Endpoint(
                scheme=cast("Scheme", row.scheme),
                host=row.host,
                port=row.port,
                username=row.username,
                password=self._cipher.decrypt(token) if token is not None else None,
            ),
            details=Details(
                name=row.name,
                comment=row.comment,
                country=row.country,
                provider=row.provider,
                paid_until=row.paid_until,
            ),
            enabled=row.enabled,
            groups=tuple(to_group(group) for group in row.groups),
            check=CheckResult(
                status=cast("CheckStatus", row.status),
                checked_at=row.checked_at,
                latency_ms=row.latency_ms,
                external_ip=row.external_ip,
                error=cast("CheckError | None", row.check_error),
            ),
            connection_version=row.connection_version,
        )

    def _apply(self, row: ProxyRow, proxy: Proxy) -> None:
        endpoint, details = proxy.endpoint, proxy.details
        password = endpoint.password
        values: dict[str, object] = {
            "scheme": endpoint.scheme,
            "host": endpoint.host,
            "port": endpoint.port,
            "username": endpoint.username,
            "password_encrypted": self._cipher.encrypt(password) if password is not None else None,
            "enabled": proxy.enabled,
            "name": details.name,
            "comment": details.comment,
            "country": details.country,
            "provider": details.provider,
            "paid_until": details.paid_until,
            "connection_version": proxy.connection_version,
            **check_values(proxy.check),
        }
        for column, value in values.items():
            setattr(row, column, value)

    async def _group_rows(self, proxies: Iterable[Proxy]) -> dict[UUID, GroupRow]:
        ids = {group.id for proxy in proxies for group in proxy.groups}
        rows = await self._session.scalars(select(GroupRow).where(GroupRow.id.in_(ids)))
        return {row.id: row for row in rows}

    async def _flush(self) -> None:
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if "uq_proxies_identity" in str(exc.orig):
                raise DuplicateProxyError from exc
            raise

    async def add(self, proxies: Iterable[Proxy]) -> None:
        """Flush new proxies into the active transaction."""
        items = list(proxies)
        async with observe_database_operation(BACKEND, "proxies.insert"):
            groups = await self._group_rows(items)
            for proxy in items:
                row = ProxyRow(id=proxy.id, groups=[groups[group.id] for group in proxy.groups])
                self._apply(row, proxy)
                self._session.add(row)
            await self._flush()

    async def _row(self, proxy_id: UUID, *, for_update: bool) -> ProxyRow | None:
        statement = (
            select(ProxyRow).where(ProxyRow.id == proxy_id).options(selectinload(ProxyRow.groups))
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(statement)).one_or_none()

    async def get(self, proxy_id: UUID, *, for_update: bool = False) -> Proxy | None:
        """Read a proxy with its groups."""
        async with observe_database_operation(BACKEND, "proxies.get"):
            row = await self._row(proxy_id, for_update=for_update)
        return self._to_proxy(row) if row is not None else None

    async def find(self, criteria: ProxyFilter) -> list[Proxy]:
        """Read matching proxies with their groups."""
        statement = (
            select(ProxyRow)
            .options(selectinload(ProxyRow.groups))
            .order_by(ProxyRow.host, ProxyRow.port, ProxyRow.username, ProxyRow.id)
        )
        if criteria.search:
            pattern = like_pattern(criteria.search)
            columns = (
                ProxyRow.host,
                ProxyRow.username,
                ProxyRow.name,
                ProxyRow.comment,
                ProxyRow.country,
                ProxyRow.provider,
                ProxyRow.external_ip,
            )
            statement = statement.where(
                or_(*(column.ilike(pattern, escape="\\") for column in columns))
            )
        if criteria.group_id is not None:
            statement = statement.where(ProxyRow.groups.any(GroupRow.id == criteria.group_id))
        if criteria.status is not None:
            statement = statement.where(ProxyRow.status == criteria.status)
        if criteria.enabled is not None:
            statement = statement.where(ProxyRow.enabled == criteria.enabled)

        async with observe_database_operation(BACKEND, "proxies.find"):
            rows = (await self._session.scalars(statement)).all()
        return [self._to_proxy(row) for row in rows]

    async def identities(self) -> set[Identity]:
        """Read the identity columns of every proxy."""
        statement = select(ProxyRow.scheme, ProxyRow.host, ProxyRow.port, ProxyRow.username)
        async with observe_database_operation(BACKEND, "proxies.identities"):
            rows = (await self._session.execute(statement)).all()
        return {(cast("Scheme", row.scheme), row.host, row.port, row.username) for row in rows}

    async def update(self, proxy: Proxy) -> None:
        """Flush changed columns and memberships into the active transaction."""
        async with observe_database_operation(BACKEND, "proxies.update"):
            row = await self._row(proxy.id, for_update=True)
            if row is None:
                return
            groups = await self._group_rows([proxy])
            self._apply(row, proxy)
            row.groups = list(groups.values())
            await self._flush()

    async def record_check(
        self,
        proxy_id: UUID,
        connection_version: int,
        result: CheckResult,
    ) -> bool:
        """Update only the check columns of an unchanged endpoint."""
        statement = (
            update(ProxyRow)
            .where(
                ProxyRow.id == proxy_id,
                ProxyRow.connection_version == connection_version,
            )
            .values(**check_values(result))
            .returning(ProxyRow.id)
        )
        async with observe_database_operation(BACKEND, "proxies.record_check"):
            return (await self._session.scalar(statement)) is not None

    async def delete(self, proxy_id: UUID) -> bool:
        """Delete a proxy; the database removes its memberships."""
        statement = delete(ProxyRow).where(ProxyRow.id == proxy_id).returning(ProxyRow.id)
        async with observe_database_operation(BACKEND, "proxies.delete"):
            return (await self._session.scalar(statement)) is not None


@final
class PostgresGroupRepository:
    """Persist groups through a SQLAlchemy session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, group: Group) -> None:
        """Flush a new group into the active transaction."""
        async with observe_database_operation(BACKEND, "groups.insert"):
            self._session.add(
                GroupRow(
                    id=group.id,
                    slug=group.slug,
                    name=group.name,
                    port=group.port,
                    sticky=group.sticky,
                )
            )
            try:
                await self._session.flush()
            except IntegrityError as exc:
                raise group_conflict(exc) from exc

    async def get(self, group_id: UUID) -> Group | None:
        """Read a group by ID."""
        async with observe_database_operation(BACKEND, "groups.get"):
            row = await self._session.get(GroupRow, group_id)
        return to_group(row) if row is not None else None

    async def get_many(self, group_ids: Collection[UUID]) -> tuple[Group, ...]:
        """Read several groups by ID."""
        statement = select(GroupRow).where(GroupRow.id.in_(group_ids)).order_by(GroupRow.name)
        async with observe_database_operation(BACKEND, "groups.get_many"):
            rows = (await self._session.scalars(statement)).all()
        return tuple(to_group(row) for row in rows)

    async def summaries(self) -> list[GroupSummary]:
        """Count members of every group in one query."""
        statement = (
            select(
                GroupRow,
                func.count(ProxyRow.id),
                func.count(ProxyRow.id).filter(ProxyRow.enabled),
            )
            .outerjoin(MEMBERS, MEMBERS.c.group_id == GroupRow.id)
            .outerjoin(ProxyRow, ProxyRow.id == MEMBERS.c.proxy_id)
            .group_by(GroupRow.id)
            .order_by(GroupRow.name, GroupRow.slug)
        )
        async with observe_database_operation(BACKEND, "groups.summaries"):
            rows = (await self._session.execute(statement)).all()
        return [
            GroupSummary(group=to_group(row), total=total, enabled=enabled)
            for row, total, enabled in rows
        ]

    async def update(self, group: Group, member_ids: Collection[UUID]) -> None:
        """Change the columns of a group except its slug and replace its memberships."""
        values = {"name": group.name, "port": group.port, "sticky": group.sticky}
        statement = update(GroupRow).where(GroupRow.id == group.id).values(values)
        async with observe_database_operation(BACKEND, "groups.update"):
            try:
                await self._session.execute(statement)
            except IntegrityError as exc:
                raise group_conflict(exc) from exc
            await self._session.execute(delete(MEMBERS).where(MEMBERS.c.group_id == group.id))
            existing = await self._session.scalars(
                select(ProxyRow.id).where(ProxyRow.id.in_(member_ids))
            )
            members = [{"proxy_id": proxy_id, "group_id": group.id} for proxy_id in existing]
            if members:
                await self._session.execute(MEMBERS.insert(), members)

    async def delete(self, group_id: UUID) -> bool:
        """Delete a group; the database removes its memberships."""
        statement = delete(GroupRow).where(GroupRow.id == group_id).returning(GroupRow.id)
        async with observe_database_operation(BACKEND, "groups.delete"):
            return (await self._session.scalar(statement)) is not None


@final
class PostgresConsumerRepository:
    """Persist consumers through a SQLAlchemy session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _conflict(exc: IntegrityError, group_id: UUID | None) -> Exception:
        if "consumers_group_id_fkey" in str(exc.orig) and group_id is not None:
            return GroupNotFoundError(group_id)
        return DuplicateConsumerError()

    async def add(self, consumer: Consumer) -> None:
        """Flush a new consumer into the active transaction."""
        async with observe_database_operation(BACKEND, "consumers.insert"):
            self._session.add(
                ConsumerRow(
                    id=consumer.id,
                    name=consumer.name,
                    group_id=consumer.group_id,
                    per_instance=consumer.per_instance,
                    instances=list(consumer.instances),
                    last_seen_at=consumer.last_seen_at,
                )
            )
            try:
                await self._session.flush()
            except IntegrityError as exc:
                raise self._conflict(exc, consumer.group_id) from exc

    async def get(self, consumer_id: UUID) -> Consumer | None:
        """Read a consumer by ID."""
        async with observe_database_operation(BACKEND, "consumers.get"):
            row = await self._session.get(ConsumerRow, consumer_id)
        return to_consumer(row) if row is not None else None

    async def find_all(self) -> list[Consumer]:
        """Read every consumer ordered by name."""
        statement = select(ConsumerRow).order_by(ConsumerRow.name)
        async with observe_database_operation(BACKEND, "consumers.find_all"):
            rows = (await self._session.scalars(statement)).all()
        return [to_consumer(row) for row in rows]

    async def update(self, consumer: Consumer) -> None:
        """Change the group and the per-instance flag."""
        statement = (
            update(ConsumerRow)
            .where(ConsumerRow.id == consumer.id)
            .values(group_id=consumer.group_id, per_instance=consumer.per_instance)
        )
        async with observe_database_operation(BACKEND, "consumers.update"):
            try:
                await self._session.execute(statement)
            except IntegrityError as exc:
                raise self._conflict(exc, consumer.group_id) from exc

    async def record_seen(self, seen: Mapping[str, Collection[str]], seen_at: datetime) -> None:
        """Upsert the instances and the time of the last sighting in one statement."""
        if not seen:
            return
        rows = [
            {
                "id": uuid4(),
                "name": name,
                "instances": sorted(set(containers)),
                "last_seen_at": seen_at,
            }
            for name, containers in sorted(seen.items())
        ]
        statement = insert(ConsumerRow).values(rows)
        statement = statement.on_conflict_do_update(
            index_elements=[ConsumerRow.name],
            set_={
                "instances": statement.excluded.instances,
                "last_seen_at": statement.excluded.last_seen_at,
            },
        )
        async with observe_database_operation(BACKEND, "consumers.record_seen"):
            await self._session.execute(statement)

    async def delete(self, consumer_id: UUID) -> bool:
        """Delete a consumer."""
        statement = (
            delete(ConsumerRow).where(ConsumerRow.id == consumer_id).returning(ConsumerRow.id)
        )
        async with observe_database_operation(BACKEND, "consumers.delete"):
            return (await self._session.scalar(statement)) is not None


@final
class PostgresUnitOfWork:
    """Own a session per use; commit explicitly and roll back everything else on exit."""

    proxies: PostgresProxyRepository
    groups: PostgresGroupRepository
    consumers: PostgresConsumerRepository

    def __init__(self, sessions: async_sessionmaker[AsyncSession], cipher: PasswordCipher) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._session: AsyncSession | None = None

    async def __aenter__(self) -> Self:
        if self._session is not None:
            raise RuntimeError("Unit of work is already active")
        self._session = self._sessions()
        self.proxies = PostgresProxyRepository(self._session, self._cipher)
        self.groups = PostgresGroupRepository(self._session)
        self.consumers = PostgresConsumerRepository(self._session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()
        if isinstance(exc, (OperationalError, InterfaceError, PoolTimeoutError)):
            raise UnavailableError("The database is unavailable") from exc

    async def commit(self) -> None:
        """Commit the active transaction and record its metrics."""
        if self._session is None:
            raise RuntimeError("Unit of work is not active")
        async with observe_database_operation(BACKEND, "commit"):
            await self._session.commit()
