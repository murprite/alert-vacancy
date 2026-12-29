from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Column as C
from sqlalchemy import Integer as I

meta = MetaData()


def pk():
    return C("id", I, primary_key=True)


def uid():
    return C(
        "uid", BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )


def pid():
    return C(
        "pid", I, ForeignKey("search_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )


def vid():
    return C("vid", I, ForeignKey("vacancies.id", ondelete="CASCADE"), nullable=False, index=True)


def payload():
    return C("data", JSON, nullable=False)


def at():
    return C("at", BigInteger, nullable=False, index=True)


def named(name):
    return Table(
        name, meta, pid(), C("value", Text, nullable=False), UniqueConstraint("pid", "value")
    )


users = Table(
    "users",
    meta,
    C("id", BigInteger, primary_key=True, autoincrement=False),
    C("active", I),
    C("paused", Boolean, default=False),
)
profiles = Table("search_profiles", meta, pk(), uid(), C("name", Text), at())
keys = named("keywords")
negative = named("excluded_keywords")
sources = named("sources")
filters = Table("filters", meta, pid(), payload(), UniqueConstraint("pid"))
channels = Table(
    "telegram_channels",
    meta,
    pk(),
    pid(),
    C("name", Text),
    C("enabled", Boolean, default=True),
    payload(),
    UniqueConstraint("pid", "name"),
)
blocked = Table("blocked_companies", meta, uid(), C("name", Text), UniqueConstraint("uid", "name"))
prefs = Table("notification_settings", meta, uid(), payload(), UniqueConstraint("uid"))
jobs = Table(
    "vacancies",
    meta,
    pk(),
    uid(),
    payload(),
    at(),
    C("link", Text, index=True),
    C("company", Text, index=True),
    C("title", Text, index=True),
    C("body", Text),
    C("digest", Text, index=True),
    C("hidden", Boolean, default=False),
)
aliases = Table(
    "vacancy_aliases", meta, uid(), vid(), C("external", Text), UniqueConstraint("uid", "external")
)


def relation(name, *extra):
    return Table(name, meta, uid(), vid(), at(), *extra, UniqueConstraint("uid", "vid"))


queue = relation(
    "notification_queue",
    C("attempt", I, default=0),
    C("retry", BigInteger, default=0),
    C("manual", Boolean),
)
sent = relation("sent_vacancies")
favorites = relation("favorites")
checks = Table(
    "source_checkpoints", meta, pid(), C("source", Text), at(), UniqueConstraint("pid", "source")
)
events = Table(
    "observations",
    meta,
    uid(),
    pid(),
    at(),
    C("source", Text),
    C("external", Text),
    C("revision", Text),
    C("status", Text),
    payload(),
    UniqueConstraint("pid", "external"),
)
Index("obs_user_time", events.c.uid, events.c.at)
