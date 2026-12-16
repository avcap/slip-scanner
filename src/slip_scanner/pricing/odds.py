"""American odds conversion."""


def american_to_decimal(american: int) -> float:
    """Decimal odds: total returned per 1 staked, stake included."""
    if -100 < american < 100:
        raise ValueError(f"American odds must be <= -100 or >= 100, got {american}")
    if american > 0:
        return 1 + american / 100
    return 1 + 100 / -american


def american_to_implied(american: int) -> float:
    """Implied probability, bookmaker margin included."""
    return 1 / american_to_decimal(american)
