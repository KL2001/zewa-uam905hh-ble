"""
Long-term statistics import for stored cuff readings.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Blood-pressure readings arrive in batches, long after they were taken,
but Home Assistant's state history can only record "now". This module
writes each reading into the recorder's long-term statistics at its REAL
time, so the statistics graph and history cards show the true timeline
for systolic, diastolic and pulse, including after a restart.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Long-term statistics are HOURLY: readings in the same local hour are
combined into one point (mean / min / max of that hour). A reading never
disappears, but two readings 10 minutes apart cannot be plotted as
separate dots here; the stored history and the per-reading bus events
keep full resolution.

The statistic id is the sensor's own entity id with source "recorder",
which attaches the data to the existing entity so its statistics graph
shows past and future points together. Re-importing the same hours is
safe: the recorder overwrites rows with the same start time, so we
simply re-import the full history after every download and at startup.
Only sensors that declare a state_class are imported.
"""
from __future__ import annotations

from datetime import UTC, datetime
import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .models import DeviceProfile, Reading

_LOGGER = logging.getLogger(__name__)


@callback
def async_import_history(
    hass: HomeAssistant,
    address: str,
    profile: DeviceProfile,
    history: list[Reading],
) -> None:
    """Import every stored reading as hourly statistics for each numeric sensor."""
    if not history or "recorder" not in hass.config.components:
        return

    # Imported lazily so the integration still loads if recorder is absent.
    from homeassistant.components.recorder.models import (  # noqa: PLC0415
        StatisticData,
        StatisticMeanType,
        StatisticMetaData,
    )
    from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
        async_import_statistics,
    )

    registry = er.async_get(hass)
    for description in profile.sensors:
        if description.state_class is None:
            continue  # flags and other non-numeric values: no statistics
        unique_id = f"{DOMAIN}_{address.replace(':', '')}_{description.key}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        if entity_id is None:
            continue

        buckets: dict[datetime, list[float]] = {}
        for reading in history:
            value = reading.values.get(description.key)
            if value is None:
                continue
            hour = reading.timestamp.astimezone(UTC).replace(
                minute=0, second=0, microsecond=0
            )
            buckets.setdefault(hour, []).append(float(value))

        stats = [
            StatisticData(
                start=start,
                mean=sum(values) / len(values),
                min=min(values),
                max=max(values),
            )
            for start, values in sorted(buckets.items())
        ]
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.ARITHMETIC,
            has_sum=False,
            name=None,
            source="recorder",
            statistic_id=entity_id,
            unit_class=None,
            unit_of_measurement=description.native_unit_of_measurement,
        )
        try:
            async_import_statistics(hass, metadata, stats)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not import statistics for %s: %s", entity_id, err)
