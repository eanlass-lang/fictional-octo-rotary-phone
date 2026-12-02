"""API-Football (api-sports.io v3) istemcisi: disk önbelleği + günlük istek bütçesi."""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path

import requests

BASE_URL = "https://v3.football.api-sports.io"


class BudgetExceeded(RuntimeError):
    pass


class ApiFootball:
    def __init__(self, api_key: str | None = None, cache_dir: Path = Path("data/cache"),
                 daily_budget: int = 95):
        self.api_key = api_key or os.environ.get("API_FOOTBALL_KEY")
        if not self.api_key:
            raise RuntimeError("API_FOOTBALL_KEY ortam değişkeni tanımlı değil")
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.daily_budget = daily_budget
        self.session = requests.Session()
        self.session.headers["x-apisports-key"] = self.api_key
        self._usage_file = self.cache_dir / "usage.json"

    # --- bütçe takibi -------------------------------------------------
    def _usage(self) -> dict:
        today = date.today().isoformat()
        if self._usage_file.exists():
            data = json.loads(self._usage_file.read_text())
            if data.get("date") == today:
                return data
        return {"date": today, "count": 0}

    def remaining(self) -> int:
        return self.daily_budget - self._usage()["count"]

    def _spend(self) -> None:
        u = self._usage()
        u["count"] += 1
        self._usage_file.write_text(json.dumps(u))

    # --- istek --------------------------------------------------------
    def get(self, endpoint: str, params: dict | None = None, max_age_hours: float = 6) -> dict:
        params = params or {}
        key = endpoint.strip("/").replace("/", "_") + "__" + "_".join(
            f"{k}-{v}" for k, v in sorted(params.items()))
        path = self.cache_dir / f"{key}.json"
        if path.exists():
            age_h = (time.time() - path.stat().st_mtime) / 3600
            if age_h < max_age_hours:
                return json.loads(path.read_text())

        if self.remaining() <= 0:
            if path.exists():  # bütçe bitti: eski önbellekle devam
                return json.loads(path.read_text())
            raise BudgetExceeded(f"Günlük istek bütçesi doldu ({endpoint})")

        for attempt in range(3):
            resp = self.session.get(f"{BASE_URL}/{endpoint.strip('/')}", params=params, timeout=30)
            self._spend()
            if resp.status_code == 429:
                time.sleep(7 * (attempt + 1))  # ücretsiz plan: dakikada 10 istek
                continue
            resp.raise_for_status()
            data = resp.json()
            errors = data.get("errors")
            if errors and errors != []:
                if "rateLimit" in str(errors):
                    time.sleep(7 * (attempt + 1))
                    continue
                raise RuntimeError(f"API hatası {endpoint}: {errors}")
            path.write_text(json.dumps(data))
            time.sleep(6.5)  # dakikada 10 istek sınırının altında kal
            return data
        raise RuntimeError(f"API {endpoint} 3 denemede yanıt vermedi")

    def get_all_pages(self, endpoint: str, params: dict, max_pages: int = 10,
                      max_age_hours: float = 6) -> list:
        out, page = [], 1
        while page <= max_pages:
            p = dict(params, page=page) if page > 1 else dict(params)
            data = self.get(endpoint, p, max_age_hours)
            out.extend(data.get("response", []))
            total = data.get("paging", {}).get("total", 1)
            if page >= total:
                break
            page += 1
        return out

    # --- kullanılan uç noktalar ----------------------------------------
    def fixtures_by_date(self, day: str, tz: str) -> list:
        return self.get("fixtures", {"date": day, "timezone": tz}, max_age_hours=3)["response"]

    def league_season_fixtures(self, league: int, season: int, max_age_days: float) -> list:
        return self.get("fixtures", {"league": league, "season": season},
                        max_age_hours=max_age_days * 24)["response"]

    def fixtures_by_ids(self, ids: list[int]) -> list:
        out = []
        for i in range(0, len(ids), 20):  # uç nokta en fazla 20 id kabul ediyor
            chunk = "-".join(str(x) for x in ids[i:i + 20])
            out.extend(self.get("fixtures", {"ids": chunk}, max_age_hours=1)["response"])
        return out


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
