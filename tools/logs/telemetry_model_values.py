"""Derived engineering properties, external/protocol overlays, and accessors for ``DashboardModel``."""

from __future__ import annotations

import math
import time
from typing import Iterable, Mapping

from tools.logs.selected_map import MAP_COUNT
from tools.logs.telemetry_model_support import (
    DERIVED_KEYS,
    HIGH_DETONATION_MASK,
    STOICH_AFR,
    _INJECTION_KEYS,
    _STOCK_FIELD_KEYS,
    _finite,
    rpm_counts,
)


class _DashboardValuesMixin:
    """Derived channels, external/protocol overlays, and state accessors for ``DashboardModel``."""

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
        vals = [
            self.engineering[k]
            for k in _INJECTION_KEYS
            if k in self.engineering and _finite(self.engineering[k])
        ]
        return sum(vals) / len(vals) if vals else None

    @property
    def target_afr(self) -> float | None:
        if not self.schema_verified:
            return None
        factor = self.engineering.get("af_state_factor")
        if _finite(factor) and factor > 0.0:
            return STOICH_AFR / float(factor)
        return None

    @property
    def lambda_error_b1_pct(self) -> float | None:
        tgt = self.target_afr
        meas = self.engineering.get("measured_afr_b1") if self.schema_verified else None
        if tgt is None or not _finite(meas) or tgt <= 0.0:
            return None
        return ((float(meas) / tgt) - 1.0) * 100.0

    @property
    def lambda_error_b2_pct(self) -> float | None:
        tgt = self.target_afr
        meas = self.engineering.get("measured_afr_b2") if self.schema_verified else None
        if tgt is None or not _finite(meas) or tgt <= 0.0:
            return None
        return ((float(meas) / tgt) - 1.0) * 100.0

    @property
    def total_fuel_trim_b1_pct(self) -> float | None:
        if not self.schema_verified:
            return None
        stft = self.engineering.get("stft_b1")
        ltft = self.engineering.get("ltft_b1")
        if not (_finite(stft) and _finite(ltft)):
            return None
        return float(stft) + float(ltft)

    @property
    def total_fuel_trim_b2_pct(self) -> float | None:
        if not self.schema_verified:
            return None
        stft = self.engineering.get("stft_b2")
        ltft = self.engineering.get("ltft_b2")
        if not (_finite(stft) and _finite(ltft)):
            return None
        return float(stft) + float(ltft)

    @property
    def idc_b1_pct(self) -> float | None:
        if not self.schema_verified or not _finite(self.stock_rpm):
            return None
        pw = self.engineering.get("injection_0")
        if not _finite(pw):
            return None
        return float(pw) * float(self.stock_rpm) / 1200.0

    @property
    def idc_b2_pct(self) -> float | None:
        if not self.schema_verified or not _finite(self.stock_rpm):
            return None
        pw = self.engineering.get("injection_1")
        if not _finite(pw):
            return None
        return float(pw) * float(self.stock_rpm) / 1200.0

    @property
    def rear_wheel_slip_pct(self) -> float | None:
        fl = self.wheel_speed_fl_kmh
        fr = self.wheel_speed_fr_kmh
        rl = self.wheel_speed_rl_kmh
        rr = self.wheel_speed_rr_kmh
        if not (_finite(fl) and _finite(fr) and _finite(rl) and _finite(rr)):
            return None
        front = 0.5 * (float(fl) + float(fr))
        if front < 5.0:
            return 0.0
        rear = 0.5 * (float(rl) + float(rr))
        return ((rear - front) / front) * 100.0

    def derived_values(self) -> dict[str, float]:
        out: dict[str, float] = {}
        isfinite = math.isfinite
        if self.schema_verified:
            eng = self.engineering
            inj0 = eng.get("injection_0")
            inj1 = eng.get("injection_1")
            inj0_ok = type(inj0) in (int, float) and isfinite(inj0)
            inj1_ok = type(inj1) in (int, float) and isfinite(inj1)
            if inj0_ok and inj1_ok:
                out["injection_average_ms"] = (float(inj0) + float(inj1)) * 0.5
            elif inj0_ok:
                out["injection_average_ms"] = float(inj0)
            elif inj1_ok:
                out["injection_average_ms"] = float(inj1)

            factor = eng.get("af_state_factor")
            if type(factor) in (int, float) and isfinite(factor) and factor > 0.0:
                tgt = STOICH_AFR / float(factor)
                out["target_afr"] = tgt
                inv_tgt = 1.0 / tgt
                meas1 = eng.get("measured_afr_b1")
                if type(meas1) in (int, float) and isfinite(meas1):
                    out["lambda_error_b1_pct"] = (float(meas1) * inv_tgt - 1.0) * 100.0
                meas2 = eng.get("measured_afr_b2")
                if type(meas2) in (int, float) and isfinite(meas2):
                    out["lambda_error_b2_pct"] = (float(meas2) * inv_tgt - 1.0) * 100.0

            stft1 = eng.get("stft_b1")
            ltft1 = eng.get("ltft_b1")
            if (
                type(stft1) in (int, float)
                and isfinite(stft1)
                and type(ltft1) in (int, float)
                and isfinite(ltft1)
            ):
                out["total_fuel_trim_b1_pct"] = float(stft1) + float(ltft1)

            stft2 = eng.get("stft_b2")
            ltft2 = eng.get("ltft_b2")
            if (
                type(stft2) in (int, float)
                and isfinite(stft2)
                and type(ltft2) in (int, float)
                and isfinite(ltft2)
            ):
                out["total_fuel_trim_b2_pct"] = float(stft2) + float(ltft2)

            srpm = self.stock_rpm
            if type(srpm) in (int, float) and isfinite(srpm):
                srpm_div = float(srpm) / 1200.0
                if inj0_ok:
                    out["idc_b1_pct"] = float(inj0) * srpm_div
                if inj1_ok:
                    out["idc_b2_pct"] = float(inj1) * srpm_div

        slip = self.rear_wheel_slip_pct
        if slip is not None and isfinite(slip):
            out["rear_wheel_slip_pct"] = float(slip)
        lg = self.longitudinal_g
        if lg is not None and isfinite(lg):
            out["longitudinal_g"] = float(lg)
        return out

    def update_external_values(
        self, values: Mapping[str, float], now: float | None = None
    ) -> bool:
        """Merge finite external sensor readings (or clear keys on NaN) into live model state."""
        ts = time.monotonic() if now is None else float(now)
        changed = False
        for raw_key, raw_val in values.items():
            if isinstance(raw_val, bool):
                continue
            try:
                num = float(raw_val)
            except (TypeError, ValueError):
                continue
            key = str(raw_key).strip()
            if not key:
                continue
            if not key.startswith("ext:"):
                key = f"ext:{key}"
            if math.isnan(num):
                if key in self.external_values:
                    del self.external_values[key]
                    self.external_updated_at[key] = ts
                    changed = True
                continue
            if not math.isfinite(num):
                continue
            self.external_values[key] = num
            self.external_updated_at[key] = ts
            changed = True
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
        changed = False
        for raw_key, raw_val in values.items():
            if isinstance(raw_val, bool):
                continue
            try:
                num = float(raw_val)
            except (TypeError, ValueError):
                continue
            key = str(raw_key).strip()
            if not key:
                continue
            if math.isnan(num):
                if key in self.protocol_values:
                    del self.protocol_values[key]
                    self.protocol_updated_at[key] = ts
                    changed = True
                continue
            if not math.isfinite(num):
                continue
            self.protocol_values[key] = num
            self.protocol_updated_at[key] = ts
            changed = True
        if logparam_values:
            for lp_key, lp_val in logparam_values.items():
                if isinstance(lp_val, bool):
                    continue
                try:
                    num = float(lp_val)
                except (TypeError, ValueError):
                    continue
                lp = str(lp_key).strip()
                if not lp:
                    continue
                if math.isnan(num):
                    if lp in self.logparam_values:
                        del self.logparam_values[lp]
                        changed = True
                    continue
                if math.isfinite(num):
                    self.logparam_values[lp] = num
                    changed = True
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

    def value(self, key, default=None):
        """Return shown value of any metric key (core, watch, derived, or stock)."""
        if key == "coolant":
            return self.coolant_551_c if self.coolant_551_c is not None else default
        if key == "selected_map":
            val = self.selected_map
            if val is not None:
                return val
        if key in ("rpm", "stock_rpm") and self.stock_rpm is not None:
            return self.stock_rpm
        if key == "vehicle_speed_kmh" and self.vehicle_speed_kmh is not None:
            return self.vehicle_speed_kmh
        if key == "tcm_gear" and self.tcm_gear is not None:
            return self.tcm_gear
        if key == "longitudinal_g" and key in self.protocol_values:
            return self.protocol_values[key]
        if key in DERIVED_KEYS:
            val = getattr(self, key, None)
            if val is not None:
                return val
            return self.protocol_values.get(key, default)
        if key.startswith("watch:"):
            wname = key[6:]
            if not self.schema_verified:
                if key in self.protocol_values:
                    return self.protocol_values[key]
                return default
            if wname in self.watch_engineering:
                return self.watch_engineering[wname]
            return self.watch_raw.get(wname, default)
        if key.startswith("ext:"):
            return self.external_values.get(key, default)
        if key in self.protocol_values:
            return self.protocol_values[key]
        if key in self.logparam_values:
            return self.logparam_values[key]
        if key in _STOCK_FIELD_KEYS:
            val = getattr(self, key, None)
            return default if val is None else val
        if not self.schema_verified:
            return default
        if key in self.engineering:
            return self.engineering[key]
        if key in self.watch_engineering:
            return self.watch_engineering[key]
        name = self._raw_keys.get(key)
        if name is not None:
            return self.raw.get(name, default)
        if key in self.watch_raw:
            return self.watch_raw[key]
        return default

    def numeric_values(self) -> dict[str, float]:
        """Return a flat dict of finite numeric channel values by canonical key."""
        cached = self._numeric_cache
        if cached is not None:
            return cached
        out: dict[str, float] = {}
        isfinite = math.isfinite
        if self.schema_verified:
            for key, val in self.engineering.items():
                t = type(val)
                if t is float:
                    if isfinite(val):
                        out[key] = val
                elif t is int:
                    out[key] = float(val)
            raw = self.raw
            for key, raw_name in self._raw_keys.items():
                val = raw.get(raw_name)
                if val is None:
                    continue
                t = type(val)
                if t is int:
                    out[key] = float(val)
                elif t is float and isfinite(val):
                    out[key] = val
            for wname, val in self.watch_engineering.items():
                if _finite(val):
                    out[f"watch:{wname}"] = float(val)
            for key, val in self.derived_values().items():
                out[key] = val
        srpm = self.stock_rpm
        if srpm is not None and isfinite(srpm):
            srpm_f = float(srpm)
            out["stock_rpm"] = srpm_f
            out["rpm"] = srpm_f
        spd = self.vehicle_speed_kmh
        if spd is not None and isfinite(spd):
            out["vehicle_speed_kmh"] = float(spd)
        tgear = self.tcm_gear
        if tgear is not None:
            out["tcm_gear"] = float(tgear)
        selected = self.selected_map
        if type(selected) is int:
            out["selected_map"] = float(selected)
        inst_dict = self.__dict__
        for skey in _STOCK_FIELD_KEYS:
            val = inst_dict.get(skey)
            if val is None:
                continue
            t = type(val)
            if t is float:
                if isfinite(val):
                    out[skey] = val
            elif t is int:
                out[skey] = float(val)
        if self.coolant_551_c is not None and isfinite(self.coolant_551_c):
            out["coolant"] = float(self.coolant_551_c)
        if self.longitudinal_g is not None and isfinite(self.longitudinal_g):
            out["longitudinal_g"] = float(self.longitudinal_g)
        for ext_key, ext_val in self.external_values.items():
            if isfinite(ext_val):
                out[ext_key] = ext_val
        for proto_key, proto_val in self.protocol_values.items():
            if isfinite(proto_val):
                out[proto_key] = proto_val
        for lp_key, lp_val in self.logparam_values.items():
            if isfinite(lp_val) and lp_key not in out:
                out[lp_key] = lp_val
        if self.rear_wheel_slip_pct is not None and isfinite(self.rear_wheel_slip_pct):
            out["rear_wheel_slip_pct"] = float(self.rear_wheel_slip_pct)
        self._numeric_cache = out
        return out

    @property
    def engine_speed_counts(self):
        return rpm_counts(self.stock_rpm)

    @property
    def telemetry_map(self):
        if not self.schema_verified:
            return None
        index = self.raw.get("active_map_index")
        if index is None:
            return None
        return index + 1 if 0 <= index < MAP_COUNT else 1

    @property
    def selected_map(self):
        number = self.telemetry_map
        if number is not None:
            return number
        if self.drive.map.number is not None:
            return self.drive.map.number
        return self._recorded_selected_map

    @property
    def high_detonation_selected(self):
        if not self.schema_verified or "knock_surface_state" not in self.raw:
            return None
        return int(bool(self.raw["knock_surface_state"] & HIGH_DETONATION_MASK))

    @property
    def telemetry_status_flags(self):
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
    def telemetry_autostart_enabled(self):
        if not self.schema_verified or "telemetry_status" not in self.raw:
            return None
        return bool(self.raw["telemetry_status"] & 0x10)

    @property
    def telemetry_autostart_saved(self):
        if not self.schema_verified or "telemetry_status" not in self.raw:
            return None
        return bool(self.raw["telemetry_status"] & 0x20)

    @property
    def telemetry_autostart_state(self):
        enabled = self.telemetry_autostart_enabled
        saved = self.telemetry_autostart_saved
        if enabled is None or saved is None:
            return None
        if enabled:
            return "on" if saved else "on (saving)"
        return "off" if saved else "off (saving)"
