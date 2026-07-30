"""Граница публичного российского каталога и внутренних источников."""

PUBLIC_PROVIDER_NAMES = frozenset({
    "JustHost",
    "Aeza",
    "VDSina",
    "Timeweb",
    "Beget",
    "FirstVDS",
    "RuVDS",
    "REG.RU",
    "Selectel",
    "Fornex",
    "SpaceWeb",
})

PUBLIC_CANDIDATES = (
    "AdminVPS", "FriendHosting", "Sprinthost",
)


def is_public_provider(name: str) -> bool:
    return name in PUBLIC_PROVIDER_NAMES
