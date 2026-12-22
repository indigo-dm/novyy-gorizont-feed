"""One-off Orion review. Only read Actions metadata and numeric job results."""
import collections
import datetime as dt
import json
import os
import statistics
import subprocess
from pathlib import Path

BASE = "https://api.github.com/repos/indigo-dm/novyy-gorizont-feed/actions/"
MSK = dt.timezone(dt.timedelta(hours=3))


def fetch(path):
    # curl strips Authorization on cross-host redirects to GitHub log storage.
    response = subprocess.run(
        ["curl", "--config", "-", "-fsSL", "--proto", "=https", "--retry", "2",
         "--max-time", "40", BASE + path],
        input=f'header = "Authorization: Bearer {os.environ["GH_TOKEN"]}"\n'.encode(),
        capture_output=True, check=True)
    return response.stdout


def result(run):
    jobs = json.loads(fetch(f"runs/{run['id']}/jobs"))["jobs"]
    job = next(j for j in jobs if j["name"] in ("mirror", "mirror (orion)"))
    for line in reversed(fetch(f"jobs/{job['id']}/logs").decode("utf8", "replace").splitlines()):
        start = line.find('{"project": "orion"')
        if start >= 0:
            row = json.loads(line[start:])
            if all(isinstance(row.get(k), (int, float)) for k in
                   ("active_bytes", "inactive_bytes", "files", "uploaded", "reused", "seconds", "channels")):
                return row
    raise ValueError("Missing counters")


def report():
    runs = []
    for page in range(1, 11):
        data = json.loads(fetch("workflows/orion-shadow.yml/runs?branch=main&per_page=100"
                                f"&created=2026-12-17T21:00:00Z..2026-12-25T20:59:59Z&page={page}"))
        runs.extend(data["workflow_runs"])
        if len(runs) >= data["total_count"]:
            break
    auto = [r for r in runs if r["actor"]["login"] == "github-actions[bot]"]
    rows, missing, gaps = [], [], []
    def date(r):
        return dt.datetime.fromisoformat(r["created_at"].replace("Z","+00:00")).astimezone(MSK)
    lines = ["# Орион · синхронизация SpaceWeb с 18 декабря 2026 года",
             f"Проверено {dt.datetime.now(MSK):%d.%m.%Y %H:%M} МСК. Автоматических запусков — {len(auto)}, "
             f"остальных — {len(runs)-len(auto)}.", ""]
    counts = collections.Counter(r["conclusion"] or r["status"] for r in auto)
    lines.append(" · ".join(f"{key} — {n}" for key,n in counts.items()))
    lines += ["", "| МСК | Статус | Секунд | Файлов | Новых | Повторно | Каналов | Активно, МиБ | Старые, МиБ |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(auto,key=date):
        status = r["conclusion"] or r["status"]
        detail = "— | — | — | — | — | — | —"
        if status == "success":
            try:
                x = result(r)
                rows.append(x)
                detail = (f"{x['seconds']} | {x['files']} | {x['uploaded']} | {x['reused']} | {x['channels']} | "
                          f"{x['active_bytes']/2**20:.2f} | {x['inactive_bytes']/2**20:.2f}")
            except (ValueError, KeyError, StopIteration, subprocess.SubprocessError):
                missing.append(r["id"])
        lines.append(f"| [{date(r):%d.%m %H:%M}]({r['html_url']}) | {status} | {detail} |")
    end = min(dt.date(2026, 12, 25), dt.datetime.now(MSK).date())
    for day in range(18, 26):
        if dt.date(2026, 12, day) > end:
            break
        if not any(date(r).day == day and r["conclusion"] == "success" for r in auto):
            gaps.append(str(day))
    lines += ["", "Дни без успешной автокопии за проверенный период — "+(", ".join(gaps) or "нет")+".",
              f"Успешных запусков без доступных счётчиков — {len(missing)}."]
    if rows:
        last = rows[-1]
        seconds = [x['seconds'] for x in rows]
        size = last["active_bytes"]+last["inactive_bytes"]
        lines += [f"Медиана копирования — {statistics.median(seconds):.1f} с, максимум — {max(seconds):.1f} с.",
                  f"Последний доступный объём копии — {size/2**20:.2f} МиБ. "
                  f"Изменение с первого полного копирования — {(size-114872439)/2**20:+.2f} МиБ. "
                  "Объём других объектов бакета не включён."]
        bucket = last.get("bucket_bytes")
        if isinstance(bucket, int):
            lines.append(f"Весь бакет — {bucket/1e9:.2f} ГБ. " +
                         ("Достигнут порог 16 ГБ." if bucket >= 16_000_000_000 else "Порог 16 ГБ не достигнут."))
    else:
        lines.append("Нет подтверждённых измерений. Проверьте автоматическую синхронизацию.")
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    text = report()
    print(text)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf8") as file:
        file.write(text)
