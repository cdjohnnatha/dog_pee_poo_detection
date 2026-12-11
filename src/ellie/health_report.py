"""Vet health log (spec 019 US5): the summary of a period, its PDF and the CSV export.

Everything is read from the store; nothing is written back except the files. The pee count is
deliberately absent (FR-020). Texts are pt-BR (FR-022). Nothing here deletes history (ADR-0005).
"""

from __future__ import annotations

import csv
import os
import statistics
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ellie import feeder, health
from ellie.counting import LOCAL_TZ, day_bounds_utc
from ellie.health import FEEDER_START_DAY

MAX_DAYS = 366  # one period is at most a year (the PDF and the payload stay small)
PAYLOAD_DAYS = 31  # the sensor carries the newest days only; the PDF has them all

YES_NO_PT = {"yes": "Sim", "no": "Não", "not_seen": "Não vi", None: "sem resposta"}
CONSISTENCY_PT = {
    "hard": "dura",
    "normal": "normal",
    "soft": "mole",
    "diarrhoea": "diarreia",
    "not_seen": "não vi",
    None: "sem resposta",
}
STATUS_PT = {
    "ate": "comeu",
    "not_eaten": "não comeu",
    "removed": "ração retirada",
    "waiting": "aguardando",
    "not_served": "não caiu",
}
WHERE_PT = health.WHERE_TEXT


def clamp_period(start: date | None, end: date | None, today: date) -> tuple[date, date]:
    """A usable period: never before the record starts, never after today, never over a year."""
    end = min(end or today, today)
    start = max(start or FEEDER_START_DAY, FEEDER_START_DAY)
    start = min(start, end)
    return max(start, end - timedelta(days=MAX_DAYS - 1)), end


def summary(store: Any, start: date, end: date, slots: list, now: datetime) -> dict:
    """The period in numbers plus every day (poops, observations, meals), oldest first."""
    days = []
    day = start
    while day <= end:
        lo, hi = day_bounds_utc(day)
        # poops before the record started (2026-12-10) were never asked about: not part of any summary
        poops = [
            p for p in store.health_poops(lo, hi) if p["started_at"] >= health.HEALTH_START_ISO
        ]
        answers = store.poop_health_for([v["id"] for v in poops])
        meals = feeder.day_meals(store, day, slots, now)
        days.append(
            {
                "day": day.isoformat(),
                "poops": health.poop_items(poops, answers),
                "observations": [health.observation_item(r) for r in store.observations(lo, hi)],
                "meals": meals,
                "meals_totals": feeder.day_totals(meals),
                "wait": wait_stats(meals),
                "avg_minutes_to_eat": _day_avg(meals),
            }
        )
        day += timedelta(days=1)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "totals": _totals(days),
        "days": days,
    }


PERIODS = (("morning", 0, 11), ("afternoon", 11, 17), ("evening", 17, 24))  # local hour of the drop


def period_of(served_at: str) -> str:
    """morning / afternoon / evening from the local hour the food dropped."""
    hour = feeder.parse(served_at).astimezone(LOCAL_TZ).hour
    return next(name for name, lo, hi in PERIODS if lo <= hour < hi)


def wait_stats(meals: list[dict]) -> dict:
    """How long she takes to go to eat, per part of the day: mean, median and meals counted.

    Only routine meals she went to eat count (a 10 g press or a meal she skipped would bend the
    average); the owner-removed ones count too, since the time to start eating is still real.
    """
    out = {}
    for name, _lo, _hi in PERIODS:
        minutes = [
            m["minutes_to_eat"]
            for m in meals
            if m["source"] == "routine"
            and m["minutes_to_eat"] is not None
            and period_of(m["served_at"]) == name
        ]
        out[name] = {
            "avg": round(statistics.mean(minutes)) if minutes else None,
            "median": round(statistics.median(minutes)) if minutes else None,
            "n": len(minutes),
        }
    return out


def _day_avg(meals: list[dict]) -> int | None:
    minutes = [
        m["minutes_to_eat"]
        for m in meals
        if m["source"] == "routine" and m["minutes_to_eat"] is not None
    ]
    return round(statistics.mean(minutes)) if minutes else None


def _totals(days: list[dict]) -> dict:
    poops = [p for d in days for p in d["poops"]]
    observations = [o for d in days for o in d["observations"]]
    meals = [m for d in days for m in d["meals"]]
    minutes = [m["minutes_to_eat"] for m in meals if m["minutes_to_eat"] is not None]
    consistency: dict[str, int] = {}
    for p in poops:
        if p["answered"] and p["consistency"]:
            consistency[p["consistency"]] = consistency.get(p["consistency"], 0) + 1
    return {
        "poops": len(poops),
        "unanswered": sum(1 for p in poops if not p["answered"]),
        "days_blood": sum(1 for d in days if any(p["blood"] == "yes" for p in d["poops"])),
        "prolapse": sum(1 for p in poops if p["prolapse"] == "yes")
        + sum(1 for o in observations if o["prolapse"]),
        "days_bum_blood": sum(
            1
            for d in days
            if any(p["bum_blood"] == "yes" for p in d["poops"])
            or any(o["bum_blood"] for o in d["observations"])
        ),
        "consistency": consistency,
        "meals": sum(1 for m in meals if m["status"] != "not_served"),
        "meals_not_eaten": sum(1 for m in meals if m["status"] == "not_eaten"),
        "meals_not_served": sum(1 for m in meals if m["status"] == "not_served"),
        "meals_removed": sum(1 for m in meals if m["status"] == "removed"),
        "expected_g": sum(d["meals_totals"]["expected_g"] for d in days),
        "eaten_g": round(sum(d["meals_totals"]["eaten_g"] for d in days), 1),
        "removed_g": round(sum(d["meals_totals"]["removed_g"] for d in days), 1),
        "median_minutes_to_eat": round(statistics.median(minutes)) if minutes else None,
        "avg_minutes_to_eat": round(statistics.mean(minutes)) if minutes else None,
        "wait_by_period": wait_stats(meals),
    }


def summary_payload(data: dict) -> dict:
    """The `ellie/health/summary` payload: the newest PAYLOAD_DAYS days, newest first."""
    return {
        "state": data["totals"]["poops"],
        "attrs": {
            "start": data["start"],
            "end": data["end"],
            "totals": data["totals"],
            "days": list(reversed(data["days"]))[:PAYLOAD_DAYS],
        },
    }


# --- formatting ---


def local_text(iso_text: str | None, fmt: str = "%d/%m/%Y %H:%M") -> str:
    if not iso_text:
        return ""
    return feeder.parse(iso_text).astimezone(LOCAL_TZ).strftime(fmt)


def _clock(iso_text: str | None) -> str:
    return local_text(iso_text, "%H:%M") if iso_text else "-"


def _grams(value: float | None) -> str:
    return "-" if value is None else f"{value:g} g"


def meal_remark(meal: dict) -> str:
    """The "Obs." text of a meal: not served, not eaten, taken by the owner, or unconfirmed."""
    removal = meal["removal"]
    if meal["status"] == "not_served":
        return "a ração não caiu"
    if meal["status"] == "not_eaten":
        return "não comeu"
    if meal["status"] == "waiting":
        return "aguardando"
    if removal and removal["by"] == "owner":
        return f"tirada por você às {_clock(removal['at'])} ({removal['minutes_after_serving']} min depois)"
    if removal:
        return f"saída brusca às {_clock(removal['at'])}: sem confirmação"
    return ""


# --- PDF ---


def _latin(text: Any) -> str:
    return str(text).encode("latin-1", "replace").decode("latin-1")


def build_pdf(
    data: dict, out: Path, photo_for: Callable[[str], Path | None], now: datetime
) -> Path:
    """Write the report. Core font only (Latin-1 covers pt-BR); photos for poops with a "Sim"."""
    from fpdf import FPDF  # imported here: only the report needs it

    class Report(FPDF):
        def footer(self) -> None:
            self.set_y(-12)
            self.set_font("Helvetica", "I", 8)
            self.cell(0, 6, _latin(f"Página {self.page_no()} de {{nb}}"), align="C")

    pdf = Report(format="A4")
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.alias_nb_pages()
    pdf.add_page()

    def line(text: str, size: int = 10, style: str = "", gap: float = 5) -> None:
        pdf.set_font("Helvetica", style, size)
        pdf.multi_cell(0, gap, _latin(text), new_x="LMARGIN", new_y="NEXT")

    totals = data["totals"]
    line("Ellie - relatório de saúde", 18, "B", 9)
    start, end = date.fromisoformat(data["start"]), date.fromisoformat(data["end"])
    line(
        f"Período: {start:%d/%m/%Y} a {end:%d/%m/%Y}   |   gerado em {local_text(feeder._iso(now))}"
    )
    pdf.ln(2)
    line("Resumo do período", 13, "B", 7)
    rows = [
        f"Cocôs registrados: {totals['poops']} (sem resposta: {totals['unanswered']})",
        f"Dias com sangue no cocô: {totals['days_blood']}",
        f"Prolapso (cocôs + observações): {totals['prolapse']}",
        f"Dias com sangue no bumbum: {totals['days_bum_blood']}",
        "Consistência: "
        + (
            ", ".join(f"{CONSISTENCY_PT[k]} {v}" for k, v in totals["consistency"].items())
            or "sem respostas"
        ),
        (
            f"Refeições: {totals['meals']} (não comeu: {totals['meals_not_eaten']}, "
            f"ração retirada por você: {totals['meals_removed']}, "
            f"não caiu: {totals['meals_not_served']})"
        ),
        (
            f"Ração esperada {_grams(totals['expected_g'])}, comida {_grams(totals['eaten_g'])}, "
            f"retirada por você {_grams(totals['removed_g'])}"
        ),
        "Mediana até ir comer: "
        + (
            "-"
            if totals["median_minutes_to_eat"] is None
            else f"{totals['median_minutes_to_eat']} min"
        ),
        "Espera média até ir comer: "
        + " | ".join(
            f"{label} {'-' if w['avg'] is None else str(w['avg']) + ' min'} ({w['n']})"
            for label, w in (
                ("manhã", totals["wait_by_period"]["morning"]),
                ("tarde", totals["wait_by_period"]["afternoon"]),
                ("noite", totals["wait_by_period"]["evening"]),
            )
        ),
    ]
    for row in rows:
        line(row)
    photos: list[tuple[str, Path]] = []
    for day in data["days"]:
        if not (day["poops"] or day["observations"] or day["meals"]):
            continue
        pdf.ln(3)
        line(f"{date.fromisoformat(day['day']):%d/%m/%Y}", 12, "B", 7)
        for p in day["poops"]:
            where = WHERE_PT.get(p["where"], "")
            text = (
                f"Cocô {_clock(p['at'])} {where}: "
                if p["answered"]
                else f"Cocô {_clock(p['at'])} {where}: SEM RESPOSTA"
            )
            if p["answered"]:
                text += (
                    f"sangue {YES_NO_PT[p['blood']]}, prolapso {YES_NO_PT[p['prolapse']]}, "
                    f"sangue no bumbum {YES_NO_PT[p['bum_blood']]}, "
                    f"consistência {CONSISTENCY_PT[p['consistency']]}"
                )
            if p.get("note"):
                text += f" - {p['note']}"
            if p.get("coprophagy") == "suspected":
                text += " [suspeita de coprofagia]"
            line(text)
            if "yes" in (p["blood"], p["prolapse"], p["bum_blood"]):
                photo = photo_for(p["visit_id"])
                if photo is not None:
                    photos.append((f"Cocô {local_text(p['at'])}", photo))
        for o in day["observations"]:
            flags = [
                t
                for t, on in (("prolapso", o["prolapse"]), ("sangue no bumbum", o["bum_blood"]))
                if on
            ]
            line(
                f"Observação {_clock(o['at'])}: {', '.join(flags) or 'nota'}"
                + (f" - {o['note']}" if o["note"] else "")
            )
        for m in day["meals"]:
            when = _clock(m["served_at"]) if m["served_at"] else f"({m['slot']})"
            eat = (
                "-" if m["minutes_to_eat"] is None else f"foi comer após {m['minutes_to_eat']} min"
            )
            text = (
                f"Refeição {when}: esperado {_grams(m['expected_g'])}, caiu {_grams(m['dropped_g'])}, "
                f"{eat}, comeu {_grams(m['eaten_g'])} [{STATUS_PT[m['status']]}]"
            )
            remark = meal_remark(m)
            if remark and remark not in STATUS_PT.values():
                text += f" - {remark}"
            line(text)
    for title, path in photos:
        pdf.add_page()
        line(title, 12, "B", 7)
        try:
            pdf.image(str(path), w=150)
        except (OSError, RuntimeError, ValueError):
            line("(foto indisponível)")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    pdf.output(str(tmp))
    os.replace(tmp, out)
    return out


# --- CSV export (FR-023, ADR-0005) ---


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)
    os.replace(tmp, path)


def export_csv(store: Any, slots: list, now: datetime, folder: Path) -> None:
    """Rewrite the four readable files with the whole history (no row is ever dropped)."""
    folder.mkdir(parents=True, exist_ok=True)
    today = now.astimezone(LOCAL_TZ).date()
    data = summary(store, FEEDER_START_DAY, max(today, FEEDER_START_DAY), slots, now)
    poops = [
        [
            local_text(p["at"]), WHERE_PT.get(p["where"], ""), YES_NO_PT[p["blood"]],
            YES_NO_PT[p["prolapse"]], YES_NO_PT[p["bum_blood"]], CONSISTENCY_PT[p["consistency"]],
            p.get("note") or "", p.get("coprophagy") or "", p["visit_id"],
        ]
        for d in data["days"] for p in d["poops"]
    ]  # fmt: skip
    _write_csv(
        folder / "poops.csv",
        ["quando", "onde", "sangue", "prolapso", "sangue no bumbum", "consistência", "nota",
         "coprofagia", "id"],
        poops,
    )  # fmt: skip
    observations = [
        [local_text(o["at"]), "sim" if o["prolapse"] else "", "sim" if o["bum_blood"] else "",
         o["note"] or "", o["id"]]
        for d in data["days"] for o in d["observations"]
    ]  # fmt: skip
    _write_csv(
        folder / "observations.csv",
        ["quando", "prolapso", "sangue no bumbum", "nota", "id"],
        observations,
    )
    meals = [
        [
            d["day"], m["slot"] or "", _clock(m["served_at"]), m["expected_g"] or "", m["dropped_g"],
            _clock(m["started_at"]), "" if m["minutes_to_eat"] is None else m["minutes_to_eat"],
            m["eaten_g"], m["removed_g"], STATUS_PT[m["status"]], meal_remark(m),
        ]
        for d in data["days"] for m in d["meals"]
    ]  # fmt: skip
    _write_csv(
        folder / "meals.csv",
        ["dia", "horário previsto", "caiu às", "esperado (g)", "caiu (g)", "começou a comer às",
         "minutos até comer", "comeu (g)", "retirada (g)", "situação", "observação"],
        meals,
    )  # fmt: skip
    events = store.feeder_events("0000", "9999")
    _write_csv(
        folder / "feeder_events.csv",
        ["quando", "tipo", "gramas", "origem", "total do dia (g)"],
        [[local_text(e["at"]), e["kind"], "" if e["grams"] is None else e["grams"],
          e["source"] or "", "" if e["day_total"] is None else e["day_total"]] for e in events],
    )  # fmt: skip
