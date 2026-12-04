"""An in-memory stand-in for the lock part of Warehouse (H-b), shared by the loader tests.

It behaves like the real statements do: taking the lock is one atomic step (a mutex plays the part of BigQuery's
serializable DML on the single lock row), a lock is free when it has no holder or its expiry has passed, renew and
release only work for the current holder. The clock can be replaced to test expiry.

Failure injection: set acquire_error, renew_error, release_error or lock_table_error to an exception, or renew_ok to
False, before the run.
"""
import threading
from datetime import datetime, timedelta, timezone


def utc_now():
    return datetime.now(timezone.utc)


class FakeLockMixin:
    # One mutex for all fakes: it plays the part of BigQuery's serializable DML on the lock row. It is a class attribute so
    # that two threads touching a fake for the first time can never create two different mutexes.
    _lock_mutex = threading.Lock()

    def _lk(self):
        """State is created on first use and never reset, so a test can set failure injection before the first call."""
        d = self.__dict__
        d.setdefault("_lock_row", None)            # None: no row yet. Else {"holder", "acquired_at", "expires_at"}
        d.setdefault("lock_clock", utc_now)
        d.setdefault("lock_calls", [])             # (operation, holder, result), in order
        for name in ("acquire_error", "renew_error", "release_error", "lock_table_error"):
            d.setdefault(name, None)
        d.setdefault("renew_ok", True)
        return d["_lock_row"]

    def ensure_lock_table(self):
        self._lk()
        if self.lock_table_error:
            raise self.lock_table_error

    def acquire_lock(self, holder, ttl_seconds):
        self._lk()
        if self.acquire_error:
            raise self.acquire_error
        with self._lock_mutex:
            now = self.lock_clock()
            row = self._lock_row
            free = row is None or row["holder"] is None or row["expires_at"] <= now
            if free:
                self._lock_row = {"holder": holder, "acquired_at": now, "expires_at": now + timedelta(seconds=ttl_seconds)}
            self.lock_calls.append(("acquire", holder, free))
            return free

    def renew_lock(self, holder, ttl_seconds):
        self._lk()
        if self.renew_error:
            raise self.renew_error
        with self._lock_mutex:
            now = self.lock_clock()
            row = self._lock_row
            ok = self.renew_ok and row is not None and row["holder"] == holder and row["expires_at"] > now
            if ok:
                row["expires_at"] = now + timedelta(seconds=ttl_seconds)
            self.lock_calls.append(("renew", holder, ok))
            return ok

    def release_lock(self, holder):
        self._lk()
        if self.release_error:
            self.lock_calls.append(("release", holder, "error"))
            raise self.release_error
        with self._lock_mutex:
            row = self._lock_row
            ok = row is not None and row["holder"] == holder
            if ok:
                row["holder"] = None
                row["expires_at"] = self.lock_clock()
            self.lock_calls.append(("release", holder, ok))
            return ok

    def lock_info(self):
        self._lk()
        with self._lock_mutex:
            return None if self._lock_row is None else dict(self._lock_row)

    # ---- helpers for the tests
    def set_lock(self, holder, expires_at, acquired_at=None):
        self._lk()
        self._lock_row = {"holder": holder, "acquired_at": acquired_at or expires_at, "expires_at": expires_at}

    def lock_is_free(self):
        row = self.lock_info()
        return row is None or row["holder"] is None or row["expires_at"] <= self.lock_clock()

    def calls(self, operation):
        self._lk()
        return [c for c in self.lock_calls if c[0] == operation]
