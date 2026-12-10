"""Configurable prices: USD per million tokens per agent:model and category.

`[prices."agent:model"]` names the price of one agent and model. Each entry
holds its `currency` (a three-letter ISO code, e.g. `USD`), its `unit`
(`per_million_tokens`) and a non-negative rate per billable category:
`input`, `output`, `cache_read` and `cache_write`. A cache write whose cost
depends on its time-to-live adds `cache_write_ttl = { "5m" = r, "1h" = r }`;
when both the usage and the price break cache writes down by TTL, the
per-TTL rates price them and the flat `cache_write` rate is the fallback for
usage that reports no breakdown.

A category the usage measured but the price does not name makes the cost
incomplete (`sin precio`), which is different from usage that was never
measured (`sin datos`). A missing price is never read as zero.
"""

import re

from . import store

CATEGORIES = ("input", "output", "cache_read", "cache_write")
TTL_BUCKETS = ("5m", "1h")
UNIT = "per_million_tokens"
CURRENCY = re.compile(r"^[A-Z]{3}$")
KEYS = ("currency", "unit", "cache_write_ttl", *CATEGORIES)


def non_negative(value):
    """Whether `value` is a non-negative number (an int or float, not a bool)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def parse_prices():
    """{key: price} of the config, validated.

    A price is `{"currency": "USD", "unit": UNIT, "rates": {...}}`; `rates`
    maps each billable category to a non-negative number and, optionally,
    `cache_write_ttl` maps "5m" and "1h" to non-negative numbers. A category
    the config leaves out is allowed (it is `sin precio`), but one that is
    present must be a non-negative number. Raises ValueError naming the
    offending `[prices."key"]` entry.
    """
    configured = store.load_config().get("prices", {})
    prices = {}
    for key, raw in configured.items():
        if not isinstance(raw, dict):
            raise ValueError(f"prices.{key!r} must be a table")
        currency = raw.get("currency")
        if not isinstance(currency, str) or not CURRENCY.match(currency):
            raise ValueError(f"prices.{key!r} needs a three-letter currency like USD")
        if raw.get("unit", UNIT) != UNIT:
            raise ValueError(f"prices.{key!r} unit must be {UNIT!r}")
        unknown = sorted(set(raw) - set(KEYS))
        if unknown:
            raise ValueError(f"prices.{key!r} names unknown keys {', '.join(unknown)}; allowed are {', '.join(KEYS)}")
        rates = {}
        for category in CATEGORIES:
            if category in raw and not non_negative(raw[category]):
                raise ValueError(f"prices.{key!r}.{category} must be a non-negative number")
            if category in raw:
                rates[category] = float(raw[category])
        ttl = raw.get("cache_write_ttl")
        if ttl is not None:
            if not isinstance(ttl, dict):
                raise ValueError(f"prices.{key!r}.cache_write_ttl must be a table of 5m and 1h")
            unknown = sorted(set(ttl) - set(TTL_BUCKETS))
            if unknown:
                raise ValueError(f"prices.{key!r}.cache_write_ttl names {', '.join(unknown)}; buckets are 5m and 1h")
            sub = {}
            for bucket in TTL_BUCKETS:
                if bucket in ttl and not non_negative(ttl[bucket]):
                    raise ValueError(f"prices.{key!r}.cache_write_ttl.{bucket} must be a non-negative number")
                if bucket in ttl:
                    sub[bucket] = float(ttl[bucket])
            rates["cache_write_ttl"] = sub
        prices[key] = {"currency": currency, "unit": UNIT, "rates": rates}
    return prices


def price_of(prices, agent, model):
    """The price of `agent:model`, or None when the config does not name it."""
    return prices.get(f"{agent}:{model}")


def cost(entry, price):
    """(amount, sin_precio, currency) of one attempt `entry` under `price`.

    `amount` sums the priced categories at `unit` (per million tokens); it is
    0.0 when nothing is priced. `sin_precio` lists the categories the usage
    measured but the price does not name; categories the usage did not
    measure are `sin datos` and are left out of the cost and of `sin_precio`.
    A cache write broken down by TTL is priced per bucket; when the buckets
    do not add up to the total, the TTL breakdown is incomplete and the flat
    rate cannot honestly replace it.
    """
    tokens = entry["tokens"]
    ttl = entry.get("cache_write_ttl") or {}
    rates = price["rates"]
    amount = 0.0
    missing = []
    for category in CATEGORIES:
        value = tokens.get(category)
        if value is None:
            continue
        if category == "cache_write" and "cache_write_ttl" in rates and ttl:
            if sum(ttl.values()) != value:
                missing.append("cache_write_ttl (reparto incompleto)")
                continue
            for bucket in TTL_BUCKETS:
                spent = ttl.get(bucket)
                if spent is None:
                    continue
                rate = rates["cache_write_ttl"].get(bucket)
                if rate is None:
                    missing.append(f"cache_write_ttl.{bucket}")
                else:
                    amount += spent / 1e6 * rate
        else:
            rate = rates.get(category)
            if rate is None:
                missing.append(category)
            else:
                amount += value / 1e6 * rate
    return amount, sorted(set(missing)), price["currency"]
