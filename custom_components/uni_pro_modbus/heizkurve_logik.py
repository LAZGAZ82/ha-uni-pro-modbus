"""Heizkurve über Home Assistant – reine Rechenlogik (ohne HA-Abhängigkeit, testbar).

Hintergrund (og 13.12.2026): Die UNI PRO kann ihre Außentemperatur nur über den
eigenen Fühler lesen (Input-Register 30004, nicht beschreibbar). Hat die Anlage
keinen eigenen Außenfühler, aber einen anderen Außentemperatur-Sensor in Home
Assistant (z. B. von der Wärmepumpe), läuft der Heizkreis an der UNI auf
Festtemperatur, und die Integration schreibt den Sollwert des Kreises passend zur
Außentemperatur nach. Die Kurve sind die vier Punkte, die ohnehin in der UNI
stehen (Sollwert bei -20, -5, +5 und +15 °C außen).
"""
from __future__ import annotations

STUETZSTELLEN = (-20.0, -5.0, 5.0, 15.0)
AUSSEN_MIN, AUSSEN_MAX = -40.0, 50.0       # alles außerhalb gilt als Fühlerfehler
SOLL_MIN, SOLL_MAX = 10.0, 90.0            # Schutzgrenzen für den geschriebenen Sollwert
RASTER = 0.5                               # Sollwert auf 0,5 K runden
HYSTERESE = 0.5                            # erst ab dieser Änderung schreiben
MIN_ABSTAND_S = 900                        # höchstens alle 15 min schreiben (schont den Reglerspeicher)


def aussen_aus_zustand(zustand: str | None) -> float | None:
    """HA-Zustand eines Sensors -> Außentemperatur oder None (unbekannt/ungültig)."""
    if zustand is None:
        return None
    try:
        wert = float(zustand)
    except (TypeError, ValueError):
        return None
    if wert != wert or not AUSSEN_MIN <= wert <= AUSSEN_MAX:  # NaN oder unplausibel
        return None
    return wert


def sollwert(aussen: float, punkte: tuple[float, float, float, float]) -> float | None:
    """Vorlauf-Sollwert aus der Kurve (linear zwischen den Stützstellen, außen gekappt).

    `punkte` = Sollwerte bei -20, -5, +5, +15 °C außen. Fehlt einer (None), gibt es
    keinen Wert – lieber nichts schreiben als raten.
    """
    if any(p is None for p in punkte):
        return None
    xs, ys = STUETZSTELLEN, [float(p) for p in punkte]
    if aussen <= xs[0]:
        wert = ys[0]
    elif aussen >= xs[-1]:
        wert = ys[-1]
    else:
        wert = ys[-1]
        for i in range(len(xs) - 1):
            if xs[i] <= aussen <= xs[i + 1]:
                anteil = (aussen - xs[i]) / (xs[i + 1] - xs[i])
                wert = ys[i] + anteil * (ys[i + 1] - ys[i])
                break
    wert = min(max(wert, SOLL_MIN), SOLL_MAX)
    return round(wert / RASTER) * RASTER


def schreiben_noetig(neu: float, aktuell: float | None, letzte_schreibung: float | None,
                     jetzt: float) -> bool:
    """Nur schreiben, wenn sich der Sollwert spürbar ändert und die Sperrzeit um ist."""
    if aktuell is not None and abs(neu - aktuell) < HYSTERESE:
        return False
    if letzte_schreibung is not None and jetzt - letzte_schreibung < MIN_ABSTAND_S:
        return False
    return True
