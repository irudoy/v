"""Derived engineering properties, overlays, and accessors for ``DashboardModel``."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

from tools.logs.selected_map import MAP_COUNT
from tools.logs.telemetry_model_support import (
    _INJECTION_KEYS,
    _STOCK_FIELD_KEYS,
    DERIVED_KEYS,
    HIGH_DETONATION_MASK,
    STOICH_AFR,
    _as_finite_float,
    _finite,
    rpm_counts,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from tools.logs.telemetry_model_support import DriveObserver

_MISSING = object()


def _strict_finite_number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        numeric = float(value)
        if math.isfinite(numeric):
            return numeric
    return None


def _parse_overlay_float(raw_val: float) -> float | None:
    if isinstance(raw_val, bool):
        return None
    try:
        num = float(raw_val)
    except (TypeError, ValueError):
        return None
    return num if math.isnan(num) or math.isfinite(num) else None


def _merge_float_map(
    target: dict[str, float],
    updated_at: dict[str, float] | None,
    values: Mapping[str, float],
    ts: float,
    *,
    prefix: str = "",
) -> bool:
    changed = False
    for raw_key, raw_val in values.items():
        num = _parse_overlay_float(raw_val)
        key = str(raw_key).strip()
        if num is None or not key:
            continue
        if prefix and not key.startswith(prefix):
            key = f"{prefix}{key}"
        if math.isnan(num):
            if key in target:
                del target[key]
                if updated_at is not None:
                    updated_at[key] = ts
                changed = True
            continue
        target[key] = num
        if updated_at is not None:
            updated_at[key] = ts
        changed = True
    return changed


class _DashboardValuesMixin:
    """Derived channels, external/protocol overlays, and state accessors for ``DashboardModel``."""

    if TYPE_CHECKING:
        coolant_551_c: float | None
        app_180_pct: float | None
        wheel_speed_fl_kmh: float | None
        wheel_speed_fr_kmh: float | None
        wheel_speed_rl_kmh: float | None
        wheel_speed_rr_kmh: float | None
        schema_verified: bool
        raw: dict[str, int]
        engineering: dict[str, object]
        watch_raw: dict[str, int]
        watch_engineering: dict[str, object]
        external_values: dict[str, float]
        external_updated_at: dict[str, float]
        protocol_values: dict[str, float]
        protocol_updated_at: dict[str, float]
        logparam_values: dict[str, float]
        _numeric_cache: dict[str, float] | None
        stock_rpm: float | None
        vehicle_speed_kmh: float | None
        tcm_gear: int | None
        longitudinal_g: float | None
        _raw_keys: dict[str, str]
        drive: DriveObserver
        _recorded_selected_map: int | None

    @property
    def coolant(self) -> float | None:
        return self.coolant_551_c

    @property
    def app_pct(self) -> float | None:
        return self.app_180_pct

    @property
    def injection_average_ms(self) -> float | None:
        if not self.schema_verified:
            return None
        vals: list[float] = []
        for k in _INJECTION_KEYS:
            if k in self.engineering:
                num = _as_finite_float(self.engineering[k])
                if num is not None:
                    vals.append(num)
        return sum(vals) / len(vals) if vals else None

    @property
    def target_afr(self) -> float | None:
        if not self.schema_verified:
            return None
        factor = _as_finite_float(self.engineering.get("af_state_factor"))
        if factor is not None and factor > 0.0:
            return STOICH_AFR / factor
        return None

    @property
    def lambda_error_b1_pct(self) -> float | None:
        tgt = self.target_afr
        meas = (
            _as_finite_float(self.engineering.get("measured_afr_b1"))
            if self.schema_verified
            else None
        )
        if tgt is None or meas is None or tgt <= 0.0:
            return None
        return ((meas / tgt) - 1.0) * 100.0

    @property
    def lambda_error_b2_pct(self) -> float | None:
        tgt = self.target_afr
        meas = (
            _as_finite_float(self.engineering.get("measured_afr_b2"))
            if self.schema_verified
            else None
        )
        if tgt is None or meas is None or tgt <= 0.0:
            return None
        return ((meas / tgt) - 1.0) * 100.0

    @property
    def total_fuel_trim_b1_pct(self) -> float | None:
        if not self.schema_verified:
            return None
        stft = _as_finite_float(self.engineering.get("stft_b1"))
        ltft = _as_finite_float(self.engineering.get("ltft_b1"))
        if stft is None or ltft is None:
            return None
        return stft + ltft

    @property
    def total_fuel_trim_b2_pct(self) -> float | None:
        if not self.schema_verified:
            return None
        stft = _as_finite_float(self.engineering.get("stft_b2"))
        ltft = _as_finite_float(self.engineering.get("ltft_b2"))
        if stft is None or ltft is None:
            return None
        return stft + ltft

    @property
    def idc_b1_pct(self) -> float | None:
        rpm = _as_finite_float(self.stock_rpm)
        if not self.schema_verified or rpm is None:
            return None
        pw = _as_finite_float(self.engineering.get("injection_0"))
        if pw is None:
            return None
        return pw * rpm / 1200.0

    @property
    def idc_b2_pct(self) -> float | None:
        rpm = _as_finite_float(self.stock_rpm)
        if not self.schema_verified or rpm is None:
            return None
        pw = _as_finite_float(self.engineering.get("injection_1"))
        if pw is None:
            return None
        return pw * rpm / 1200.0

    @property
    def rear_wheel_slip_pct(self) -> float | None:
        fl = _as_finite_float(self.wheel_speed_fl_kmh)
        fr = _as_finite_float(self.wheel_speed_fr_kmh)
        rl = _as_finite_float(self.wheel_speed_rl_kmh)
        rr = _as_finite_float(self.wheel_speed_rr_kmh)
        if fl is None or fr is None or rl is None or rr is None:
            return None
        front = 0.5 * (fl + fr)
        if front < 5.0:
            return 0.0
        rear = 0.5 * (rl + rr)
        return ((rear - front) / front) * 100.0

    def _populate_derived_injection(self, out: dict[str, float]) -> None:
        eng = self.engineering
        inj0 = _strict_finite_number(eng.get("injection_0"))
        inj1 = _strict_finite_number(eng.get("injection_1"))
        if inj0 is not None and inj1 is not None:
            out["injection_average_ms"] = (inj0 + inj1) * 0.5
        elif inj0 is not None:
            out["injection_average_ms"] = inj0
        elif inj1 is not None:
            out["injection_average_ms"] = inj1

        srpm = _strict_finite_number(self.stock_rpm)
        if srpm is not None:
            srpm_div = srpm / 1200.0
            if inj0 is not None:
                out["idc_b1_pct"] = inj0 * srpm_div
            if inj1 is not None:
                out["idc_b2_pct"] = inj1 * srpm_div

    def _populate_derived_fuel(self, out: dict[str, float]) -> None:
        eng = self.engineering
        factor = _strict_finite_number(eng.get("af_state_factor"))
        if factor is not None and factor > 0.0:
            tgt = STOICH_AFR / factor
            out["target_afr"] = tgt
            inv_tgt = 1.0 / tgt
            meas1 = _strict_finite_number(eng.get("measured_afr_b1"))
            if meas1 is not None:
                out["lambda_error_b1_pct"] = (meas1 * inv_tgt - 1.0) * 100.0
            meas2 = _strict_finite_number(eng.get("measured_afr_b2"))
            if meas2 is not None:
                out["lambda_error_b2_pct"] = (meas2 * inv_tgt - 1.0) * 100.0

        for bank in ("b1", "b2"):
            stft = _strict_finite_number(eng.get(f"stft_{bank}"))
            ltft = _strict_finite_number(eng.get(f"ltft_{bank}"))
            if stft is not None and ltft is not None:
                out[f"total_fuel_trim_{bank}_pct"] = stft + ltft

    def derived_values(self) -> dict[str, float]:
        out: dict[str, float] = {}
        if self.schema_verified:
            self._populate_derived_injection(out)
            self._populate_derived_fuel(out)
        slip = self.rear_wheel_slip_pct
        if slip is not None and math.isfinite(slip):
            out["rear_wheel_slip_pct"] = float(slip)
        lg = self.longitudinal_g
        if lg is not None and math.isfinite(lg):
            out["longitudinal_g"] = float(lg)
        return out

    def update_external_values(self, values: Mapping[str, float], now: float | None = None) -> bool:
        """Merge finite external sensor readings (or clear keys on NaN) into live model state."""
        ts = time.monotonic() if now is None else float(now)
        changed = _merge_float_map(
            self.external_values,
            self.external_updated_at,
            values,
            ts,
            prefix="ext:",
        )
        if changed:
            self._numeric_cache = None
        return changed

    def clear_external_values(self, keys: Iterable[str] | None = None) -> bool:
        """Remove stale external sensor values (all or a specific subset of keys)."""
        changed = False
        if keys is None:
            if self.external_values or self.external_updated_at:
                self.external_values.clear()
                self.external_updated_at.clear()
                changed = True
        else:
            for key in keys:
                if key in self.external_values:
                    del self.external_values[key]
                    changed = True
                if key in self.external_updated_at:
                    del self.external_updated_at[key]
                    changed = True
        if changed:
            self._numeric_cache = None
        return changed

    def update_protocol_values(
        self,
        values: Mapping[str, float],
        *,
        logparam_values: Mapping[str, float] | None = None,
        now: float | None = None,
    ) -> bool:
        """Merge finite diagnostic protocol readings (OBD-II / UDS / SSM) into model state."""
        ts = time.monotonic() if now is None else float(now)
        changed = _merge_float_map(self.protocol_values, self.protocol_updated_at, values, ts)
        if logparam_values is not None and logparam_values:
            changed = _merge_float_map(self.logparam_values, None, logparam_values, ts) or changed
        if changed:
            self._numeric_cache = None
        return changed

    def clear_protocol_values(
        self,
        keys: Iterable[str] | None = None,
        *,
        logparams: Iterable[str] | None = None,
    ) -> bool:
        """Remove stale diagnostic protocol values (all or a specific subset)."""
        changed = False
        if keys is None:
            if self.protocol_values or self.protocol_updated_at or self.logparam_values:
                self.protocol_values.clear()
                self.protocol_updated_at.clear()
                self.logparam_values.clear()
                changed = True
        else:
            for key in keys:
                if key in self.protocol_values:
                    del self.protocol_values[key]
                    changed = True
                if key in self.protocol_updated_at:
                    del self.protocol_updated_at[key]
                    changed = True
            if logparams is not None:
                for lp in logparams:
                    if lp in self.logparam_values:
                        del self.logparam_values[lp]
                        changed = True
        if changed:
            self._numeric_cache = None
        return changed

    def _primary_context_value(self, key: str, default: object) -> object:
        if key == "coolant":
            return self.coolant_551_c if self.coolant_551_c is not None else default
        if key == "selected_map" and self.selected_map is not None:
            return self.selected_map
        if key in ("rpm", "stock_rpm") and self.stock_rpm is not None:
            return self.stock_rpm
        if key == "vehicle_speed_kmh" and self.vehicle_speed_kmh is not None:
            return self.vehicle_speed_kmh
        if key == "tcm_gear" and self.tcm_gear is not None:
            return self.tcm_gear
        return _MISSING

    def _overlay_or_derived_value(self, key: str, default: object) -> object:
        result: object = _MISSING
        if key == "longitudinal_g" and key in self.protocol_values:
            result = self.protocol_values[key]
        elif key in DERIVED_KEYS:
            val = getattr(self, key, None)
            result = val if val is not None else self.protocol_values.get(key, default)
        elif key.startswith("watch:"):
            wname = key[6:]
            if not self.schema_verified:
                result = self.protocol_values.get(key, default)
            else:
                result = self.watch_engineering.get(wname, self.watch_raw.get(wname, default))
        elif key.startswith("ext:"):
            result = self.external_values.get(key, default)
        elif key in self.protocol_values:
            result = self.protocol_values[key]
        elif key in self.logparam_values:
            result = self.logparam_values[key]
        return result

    def _telemetry_field_value(self, key: str, default: object) -> object:
        if not self.schema_verified:
            return default
        if key in self.engineering:
            return self.engineering[key]
        if key in self.watch_engineering:
            return self.watch_engineering[key]
        name = self._raw_keys.get(key)
        if name is not None:
            return self.raw.get(name, default)
        return self.watch_raw.get(key, default)

    def value(self, key: str, default: object = None) -> object:
        """Return shown value of any metric key (core, watch, derived, or stock)."""
        found = self._primary_context_value(key, default)
        if found is not _MISSING:
            return found
        found = self._overlay_or_derived_value(key, default)
        if found is not _MISSING:
            return found
        if key in _STOCK_FIELD_KEYS:
            val = getattr(self, key, None)
            return default if val is None else val
        return self._telemetry_field_value(key, default)

    def _populate_verified_numeric(self, out: dict[str, float]) -> None:
        for key, val in self.engineering.items():
            num = _strict_finite_number(val)
            if num is not None:
                out[key] = num
        raw = self.raw
        for key, raw_name in self._raw_keys.items():
            num = _strict_finite_number(raw.get(raw_name))
            if num is not None:
                out[key] = num
        for wname, val in self.watch_engineering.items():
            if _finite(val):
                out[f"watch:{wname}"] = float(val)
        out.update(self.derived_values())

    def _populate_context_numeric(self, out: dict[str, float]) -> None:
        isfinite = math.isfinite
        if self.stock_rpm is not None and isfinite(self.stock_rpm):
            srpm_f = float(self.stock_rpm)
            out["stock_rpm"] = srpm_f
            out["rpm"] = srpm_f
        if self.vehicle_speed_kmh is not None and isfinite(self.vehicle_speed_kmh):
            out["vehicle_speed_kmh"] = float(self.vehicle_speed_kmh)
        if self.tcm_gear is not None:
            out["tcm_gear"] = float(self.tcm_gear)
        selected = self.selected_map
        if type(selected) is int:
            out["selected_map"] = float(selected)
        inst_dict = self.__dict__
        for skey in _STOCK_FIELD_KEYS:
            num = _strict_finite_number(inst_dict.get(skey))
            if num is not None:
                out[skey] = num
        if self.coolant_551_c is not None and isfinite(self.coolant_551_c):
            out["coolant"] = float(self.coolant_551_c)
        if self.longitudinal_g is not None and isfinite(self.longitudinal_g):
            out["longitudinal_g"] = float(self.longitudinal_g)

    def numeric_values(self) -> dict[str, float]:
        """Return a flat dict of finite numeric channel values by canonical key."""
        cached = self._numeric_cache
        if cached is not None:
            return cached
        out: dict[str, float] = {}
        isfinite = math.isfinite
        if self.schema_verified:
            self._populate_verified_numeric(out)
        self._populate_context_numeric(out)
        out.update({k: v for k, v in self.external_values.items() if isfinite(v)})
        out.update({k: v for k, v in self.protocol_values.items() if isfinite(v)})
        for lp_key, lp_val in self.logparam_values.items():
            if isfinite(lp_val) and lp_key not in out:
                out[lp_key] = lp_val
        if self.rear_wheel_slip_pct is not None and isfinite(self.rear_wheel_slip_pct):
            out["rear_wheel_slip_pct"] = float(self.rear_wheel_slip_pct)
        self._numeric_cache = out
        return out

    @property
    def engine_speed_counts(self) -> int | None:
        return rpm_counts(self.stock_rpm)

    @property
    def telemetry_map(self) -> int | None:
        if not self.schema_verified:
            return None
        index = self.raw.get("active_map_index")
        if index is None:
            return None
        return index + 1 if 0 <= index < MAP_COUNT else 1

    @property
    def selected_map(self) -> int | None:
        number = self.telemetry_map
        if number is not None:
            return number
        if self.drive.map.number is not None:
            return int(self.drive.map.number)
        return self._recorded_selected_map

    @property
    def high_detonation_selected(self) -> int | None:
        if not self.schema_verified or "knock_surface_state" not in self.raw:
            return None
        return int(bool(self.raw["knock_surface_state"] & HIGH_DETONATION_MASK))

    @property
    def telemetry_status_flags(self) -> dict[str, bool]:
        if not self.schema_verified:
            return {}
        value = self.raw.get("telemetry_status", 0)
        return {
            "overrun_latched": bool(value & 0x01),
            "abort_latched": bool(value & 0x02),
            "event_overflow": bool(value & 0x04),
            "preempted": bool(value & 0x08),
        }

    @property
    def telemetry_autostart_enabled(self) -> bool | None:
        if not self.schema_verified or "telemetry_status" not in self.raw:
            return None
        return bool(self.raw["telemetry_status"] & 0x10)

    @property
    def telemetry_autostart_saved(self) -> bool | None:
        if not self.schema_verified or "telemetry_status" not in self.raw:
            return None
        return bool(self.raw["telemetry_status"] & 0x20)

    @property
    def telemetry_autostart_state(self) -> str | None:
        enabled = self.telemetry_autostart_enabled
        saved = self.telemetry_autostart_saved
        if enabled is None or saved is None:
            return None
        if enabled:
            return "on" if saved else "on (saving)"
        return "off" if saved else "off (saving)"
