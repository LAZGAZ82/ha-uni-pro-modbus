"""Heizkurve über Home Assistant (opt-in, ab 0.4.0).

Für die gewählten Heizkreise liest die Integration einen Außentemperatur-Sensor
aus Home Assistant, rechnet mit den Kurvenpunkten aus der UNI den Sollwert und
schreibt ihn in das Festtemperatur-Register des Kreises (z. B. 40102 für CO1).
Voraussetzung am Regler: Wetterführung des Kreises aus, also Festtemperatur.

Sicherungen:
- Sensor unbekannt/unplausibel -> nichts schreiben, letzter Sollwert bleibt.
- Kurvenpunkte noch nicht gelesen -> nichts schreiben.
- Höchstens alle 15 min und nur ab 0,5 K Änderung (Reglerspeicher).
- Schreibfehler werden geloggt, der normale Betrieb läuft weiter.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from .coordinator import UniProModbusCoordinator
from .heizkurve_logik import aussen_aus_zustand, schreiben_noetig, sollwert
from .registers import ActiveRegisters

_LOGGER = logging.getLogger(__name__)


@dataclass
class KreisStand:
    """Was der Sensor „Heizkurve (HA)“ anzeigt."""
    index: int
    berechnet: float | None = None
    aussen: float | None = None
    letzte_schreibung: float | None = None      # time.time()
    geschrieben: float | None = None
    status: str = "wartet"
    zuhoerer: list = field(default_factory=list)

    def melden(self) -> None:
        for f in list(self.zuhoerer):
            f()


class HeizkurveSteuerung:
    def __init__(self, hass: HomeAssistant, coordinator: UniProModbusCoordinator,
                 active: ActiveRegisters, sensor_id: str, kreise: list[int]) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._sensor_id = sensor_id
        self._kreise = [c for c in active.circuits if c.index in kreise]
        self.staende = {c.index: KreisStand(c.index) for c in self._kreise}
        self._laeuft = False
        self._abmelden: list = []

    @callback
    def start(self) -> None:
        self._abmelden.append(async_track_state_change_event(
            self._hass, [self._sensor_id], self._bei_aenderung))
        self._abmelden.append(self._coordinator.async_add_listener(self._bei_poll))
        self._anstossen()  # gleich beim Start einmal rechnen, nicht erst beim nächsten Poll

    @callback
    def stop(self) -> None:
        for f in self._abmelden:
            f()
        self._abmelden.clear()

    @callback
    def _bei_aenderung(self, _event: Event) -> None:
        self._anstossen()

    @callback
    def _bei_poll(self) -> None:
        self._anstossen()

    @callback
    def _anstossen(self) -> None:
        if not self._laeuft:
            self._hass.async_create_task(self._pruefen())

    async def _pruefen(self) -> None:
        self._laeuft = True
        try:
            zustand = self._hass.states.get(self._sensor_id)
            aussen = aussen_aus_zustand(zustand.state if zustand else None)
            for kreis in self._kreise:
                stand = self.staende[kreis.index]
                stand.aussen = aussen
                if aussen is None:
                    stand.status = "Außenfühler ungültig – Sollwert bleibt"
                    stand.berechnet = None
                    stand.melden()
                    continue
                c = self._coordinator
                punkte = (c.get_value(kreis.curve_minus20), c.get_value(kreis.curve_minus5),
                          c.get_value(kreis.curve_plus5), c.get_value(kreis.curve_plus15))
                neu = sollwert(aussen, punkte)
                stand.berechnet = neu
                if neu is None:
                    stand.status = "Kurvenpunkte noch nicht gelesen"
                    stand.melden()
                    continue
                aktuell = c.get_value(kreis.set_temp)
                jetzt = time.time()
                if not schreiben_noetig(neu, aktuell, stand.letzte_schreibung, jetzt):
                    stand.status = "aktiv"
                    stand.melden()
                    continue
                try:
                    await c.async_write(kreis.set_temp, neu)
                except Exception as err:  # noqa: BLE001 – nie den Betrieb stören
                    stand.status = f"Schreibfehler: {err}"
                    _LOGGER.warning("Heizkurve CO%s: Sollwert %.1f nicht geschrieben: %s",
                                    kreis.index, neu, err)
                else:
                    stand.letzte_schreibung, stand.geschrieben = jetzt, neu
                    stand.status = "aktiv"
                    _LOGGER.info("Heizkurve CO%s: außen %.1f °C -> Sollwert %.1f °C geschrieben (vorher %s)",
                                 kreis.index, aussen, neu, aktuell)
                stand.melden()
        finally:
            self._laeuft = False
