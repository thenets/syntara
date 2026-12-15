"""Unit tests for the token bucket Lua script's bucket behaviour.

The tests run the real Lua script shipped by
:class:`~syntara.rate_limiting.redis_client.RateLimitRedisClient` with a
system Lua interpreter against an in-memory key, so the bucket semantics
(refill, TTL, config changes) are exercised without a Redis server.
"""

from __future__ import annotations

import functools
import shutil
import subprocess

import pytest

from syntara.rate_limiting.redis_client import _RATE_LIMIT_LUA

_KEY = "syntara:rate_limit:user:test"


@functools.lru_cache(maxsize=1)
def _find_lua_interpreter() -> str | None:
    """Return the path of a Lua interpreter able to run the script, if any."""
    for name in ("luajit", "lua5.4", "lua5.3", "lua5.2", "lua5.1", "lua"):
        path = shutil.which(name)
        if path is not None:
            return path
    return None


class LuaBucket:
    """A single in-memory Redis key driven by the real rate limit script."""

    def __init__(self, lua_bin: str) -> None:
        """Store the interpreter path and start with an empty key."""
        self._lua_bin = lua_bin
        self.fields: dict[str, float] = {}
        self.ttl: float | None = None

    def execute(self, max_tokens: int, window_seconds: int, now_ts: float) -> tuple[bool, int, float]:
        """Run one rate limit check and apply its side effects to the key."""
        seed = ", ".join(f"['{name}'] = {value!r}" for name, value in self.fields.items())
        argv = ", ".join(f"'{value}'" for value in (max_tokens, window_seconds, now_ts))
        harness = (
            f"local KEYS = {{'{_KEY}'}}\n"
            f"local ARGV = {{{argv}}}\n"
            f"local hash = {{{seed}}}\n"
            "local ttl = nil\n"
            "redis = {}\n"
            "function redis.call(cmd, key, ...)\n"
            "    cmd = string.upper(cmd)\n"
            "    local args = {...}\n"
            "    if cmd == 'HMGET' then\n"
            "        local out = {}\n"
            "        for i = 1, #args do\n"
            "            local value = hash[args[i]]\n"
            "            if value == nil then value = false end\n"
            "            out[i] = value\n"
            "        end\n"
            "        return out\n"
            "    elseif cmd == 'HMSET' then\n"
            "        local i = 1\n"
            "        while i < #args do\n"
            "            hash[args[i]] = args[i + 1]\n"
            "            i = i + 2\n"
            "        end\n"
            "        return true\n"
            "    elseif cmd == 'EXPIRE' then\n"
            "        ttl = tonumber(args[1])\n"
            "        return true\n"
            "    end\n"
            "    error('unexpected redis command: ' .. cmd)\n"
            "end\n"
            "local result = (function()\n"
            f"{_RATE_LIMIT_LUA}"
            "end)()\n"
            "print('RESULT', result[1], result[2], tostring(result[3]))\n"
            "for k, v in pairs(hash) do print('FIELD', k, tostring(v)) end\n"
            "print('TTL', tostring(ttl))\n"
        )
        proc = subprocess.run(  # noqa: S603 - interpreter and script come from the repo, not test input
            [self._lua_bin, "-e", harness],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            pytest.fail(f"Lua interpreter failed:\n{proc.stderr}")

        allowed: bool | None = None
        remaining: int | None = None
        reset_epoch: float | None = None
        new_fields: dict[str, float] = {}
        for line in proc.stdout.splitlines():
            parts = line.split()
            if parts[0] == "RESULT":
                allowed = parts[1] == "1"
                remaining = int(parts[2])
                reset_epoch = float(parts[3])
            elif parts[0] == "FIELD":
                new_fields[parts[1]] = float(parts[2])
            elif parts[0] == "TTL":
                self.ttl = None if parts[1] == "nil" else float(parts[1])
        assert allowed is not None, proc.stdout
        assert remaining is not None, proc.stdout
        assert reset_epoch is not None, proc.stdout

        self.fields = new_fields
        return allowed, remaining, reset_epoch


@pytest.fixture
def bucket() -> LuaBucket:
    """Provide a bucket backed by a system Lua interpreter, if present."""
    lua_bin = _find_lua_interpreter()
    if lua_bin is None:
        pytest.skip("no Lua interpreter available to run the rate limit script")
    return LuaBucket(lua_bin)


class TestRateLimitScript:
    """Tests for the token bucket semantics of the Lua script."""

    def test_first_request_initialises_full_bucket(self, bucket: LuaBucket) -> None:
        allowed, remaining, reset_epoch = bucket.execute(10, 60, 1000.0)

        assert (allowed, remaining) == (True, 9)
        assert reset_epoch == pytest.approx(1060.0)
        assert bucket.ttl == pytest.approx(61.0)

    def test_same_config_refills_with_elapsed_time(self, bucket: LuaBucket) -> None:
        bucket.execute(10, 60, 1000.0)

        allowed, remaining, reset_epoch = bucket.execute(10, 60, 1030.0)

        assert (allowed, remaining) == (True, 9)
        assert reset_epoch == pytest.approx(1090.0)

    def test_denied_when_drained_until_refill(self, bucket: LuaBucket) -> None:
        for _ in range(10):
            allowed, _, _ = bucket.execute(10, 60, 1000.0)
            assert allowed

        allowed, remaining, reset_epoch = bucket.execute(10, 60, 1000.0)

        assert allowed is False
        assert remaining == 0
        assert reset_epoch == pytest.approx(1006.0)

        allowed, remaining, _ = bucket.execute(10, 60, 1006.0)
        assert (allowed, remaining) == (True, 0)

    def test_raised_limit_does_not_reprice_idle_time(self, bucket: LuaBucket) -> None:
        for _ in range(10):
            bucket.execute(10, 60, 1000.0)

        # 30 seconds of idle time accrued under the old, lower limit
        allowed, remaining, reset_epoch = bucket.execute(100, 60, 1030.0)

        assert (allowed, remaining) == (True, 99)
        assert reset_epoch == pytest.approx(1090.0)
        assert bucket.fields["tokens"] == pytest.approx(99.0)
        assert bucket.fields["last_ts"] == pytest.approx(1030.0)
        assert bucket.fields["max_tokens"] == pytest.approx(100.0)
        assert bucket.ttl == pytest.approx(61.0)

    def test_window_change_resets_bucket_instead_of_refilling(self, bucket: LuaBucket) -> None:
        bucket.execute(10, 60, 1000.0)

        allowed, remaining, reset_epoch = bucket.execute(10, 600, 1005.0)

        assert (allowed, remaining) == (True, 9)
        assert reset_epoch == pytest.approx(1605.0)
        assert bucket.fields["tokens"] == pytest.approx(9.0)
        assert bucket.fields["window"] == pytest.approx(600.0)
        assert bucket.ttl == pytest.approx(601.0)

    def test_key_without_stored_config_is_reset(self, bucket: LuaBucket) -> None:
        # Key written before the config fields existed: no repricing of old state
        bucket.fields = {"tokens": 0.0, "last_ts": 990.0}

        allowed, remaining, reset_epoch = bucket.execute(10, 60, 1000.0)

        assert (allowed, remaining) == (True, 9)
        assert reset_epoch == pytest.approx(1060.0)
