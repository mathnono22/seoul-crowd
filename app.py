"""
서울 실시간 혼잡도 대시보드 (지능사물인터넷 기말 프로젝트)

- 서울시 실시간 도시데이터(citydata) Open API를 10분 간격으로 수집 -> SQLite 저장
- 수집 데이터를 가공해 '혼잡 추세 / 가장 한산한 시간 / 방문 추천' 정보를 생성
- Flask 웹서버로 어디서나 접속 가능한 대시보드 + JSON API 제공 (AWS EC2 배포용)

환경변수
  SEOUL_API_KEY  (필수) 서울 열린데이터광장 인증키
  AREAS          관심 지역 목록 (쉼표 구분)  기본: 강남역 외 5곳
  INTERVAL_SEC   수집 주기(초)               기본: 600
  DB_PATH        SQLite 파일 경로            기본: data.db
  START_COLLECTOR 1이면 서버 시작 시 수집 스레드 실행 (기본 1)
"""
import json
import logging
import os
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

API_KEY = os.environ.get("SEOUL_API_KEY", "")
AREAS = [
    a.strip()
    for a in os.environ.get(
        "AREAS", "강남역,홍대입구역(2호선),성수카페거리,명동 관광특구,서울역,여의도"
    ).split(",")
    if a.strip()
]
INTERVAL_SEC = int(os.environ.get("INTERVAL_SEC", "600"))
DB_PATH = os.environ.get("DB_PATH", "data.db")

LEVELS = ["여유", "보통", "약간 붐빔", "붐빔"]
AGE_KEYS = [f"PPLTN_RATE_{a}" for a in (0, 10, 20, 30, 40, 50, 60, 70)]
AGE_LABELS = ["10세미만", "10대", "20대", "30대", "40대", "50대", "60대", "70대+"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
app = Flask(__name__)
db_lock = threading.Lock()


# ───────────────────────── DB ─────────────────────────
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db_lock, get_conn() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                area TEXT NOT NULL,
                ppltn_time TEXT NOT NULL,
                congest_lvl TEXT,
                congest_msg TEXT,
                pop_min INTEGER,
                pop_max INTEGER,
                male_rate REAL,
                female_rate REAL,
                age_rates TEXT,
                resnt_rate REAL,
                non_resnt_rate REAL,
                temp REAL,
                weather_msg TEXT,
                forecast TEXT,
                UNIQUE(area, ppltn_time)
            )"""
        )


def save_snapshot(area, d):
    with db_lock, get_conn() as c:
        c.execute(
            """INSERT OR IGNORE INTO snapshots
            (area, ppltn_time, congest_lvl, congest_msg, pop_min, pop_max,
             male_rate, female_rate, age_rates, resnt_rate, non_resnt_rate,
             temp, weather_msg, forecast)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                area, d["ppltn_time"], d["congest_lvl"], d["congest_msg"],
                d["pop_min"], d["pop_max"], d["male_rate"], d["female_rate"],
                json.dumps(d["age_rates"]), d["resnt_rate"], d["non_resnt_rate"],
                d["temp"], d["weather_msg"], json.dumps(d["forecast"], ensure_ascii=False),
            ),
        )


def row_to_dict(r):
    d = dict(r)
    d["age_rates"] = json.loads(d["age_rates"] or "[]")
    d["forecast"] = json.loads(d["forecast"] or "[]")
    d["pop_mid"] = (
        (d["pop_min"] + d["pop_max"]) // 2
        if d["pop_min"] is not None and d["pop_max"] is not None
        else None
    )
    return d


# ───────────────────────── 수집 / 파싱 ─────────────────────────
def _int(s):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def _float(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_citydata(xml_text):
    """citydata XML -> dict. 구조가 중첩되어 있어도 태그명으로 탐색한다."""
    root = ET.fromstring(xml_text)

    live = None
    for el in root.iter("LIVE_PPLTN_STTS"):
        if el.find("PPLTN_TIME") is not None:
            live = el
            break
    if live is None:
        return None

    forecast = []
    for el in root.iter("FCST_PPLTN"):
        if el.find("FCST_TIME") is not None:
            forecast.append(
                {
                    "time": el.findtext("FCST_TIME"),
                    "lvl": el.findtext("FCST_CONGEST_LVL"),
                    "min": _int(el.findtext("FCST_PPLTN_MIN")),
                    "max": _int(el.findtext("FCST_PPLTN_MAX")),
                }
            )

    temp, weather_msg = None, None
    for el in root.iter("WEATHER_STTS"):
        if el.find("TEMP") is not None:
            temp = _float(el.findtext("TEMP"))
            weather_msg = el.findtext("PCP_MSG")
            break

    return {
        "ppltn_time": live.findtext("PPLTN_TIME"),
        "congest_lvl": live.findtext("AREA_CONGEST_LVL"),
        "congest_msg": live.findtext("AREA_CONGEST_MSG"),
        "pop_min": _int(live.findtext("AREA_PPLTN_MIN")),
        "pop_max": _int(live.findtext("AREA_PPLTN_MAX")),
        "male_rate": _float(live.findtext("MALE_PPLTN_RATE")),
        "female_rate": _float(live.findtext("FEMALE_PPLTN_RATE")),
        "age_rates": [_float(live.findtext(k)) or 0.0 for k in AGE_KEYS],
        "resnt_rate": _float(live.findtext("RESNT_PPLTN_RATE")),
        "non_resnt_rate": _float(live.findtext("NON_RESNT_PPLTN_RATE")),
        "temp": temp,
        "weather_msg": weather_msg,
        "forecast": forecast,
    }


def fetch_area(area):
    url = "http://openapi.seoul.go.kr:8088/{}/xml/citydata/1/5/{}".format(
        API_KEY, quote(area)
    )
    res = requests.get(url, timeout=15)
    res.raise_for_status()
    return parse_citydata(res.text)


def collect_all():
    for area in AREAS:
        try:
            data = fetch_area(area)
            if data:
                save_snapshot(area, data)
                logging.info("수집 성공 %s %s (%s~%s명, %s)", area, data["ppltn_time"],
                             data["pop_min"], data["pop_max"], data["congest_lvl"])
            else:
                logging.warning("데이터 구조를 찾지 못함: %s", area)
        except Exception as e:  # 한 지역 실패가 전체를 막지 않도록
            logging.error("수집 오류 %s: %s", area, e)
        time.sleep(1)


def collector_loop():
    while True:
        collect_all()
        time.sleep(INTERVAL_SEC)


# ───────────────────────── 데이터 가공 (인사이트) ─────────────────────────
def latest_row(area):
    with db_lock, get_conn() as c:
        r = c.execute(
            "SELECT * FROM snapshots WHERE area=? ORDER BY ppltn_time DESC LIMIT 1", (area,)
        ).fetchone()
    return row_to_dict(r) if r else None


def history_rows(area, limit):
    with db_lock, get_conn() as c:
        rs = c.execute(
            "SELECT * FROM snapshots WHERE area=? ORDER BY ppltn_time DESC LIMIT ?",
            (area, limit),
        ).fetchall()
    return [row_to_dict(r) for r in reversed(rs)]


def hourly_pattern(area):
    """누적 데이터로 시간대(0~23시)별 평균 인구 계산."""
    with db_lock, get_conn() as c:
        rs = c.execute(
            "SELECT ppltn_time, pop_min, pop_max FROM snapshots WHERE area=?", (area,)
        ).fetchall()
    buckets = defaultdict(list)
    for r in rs:
        if r["pop_min"] is None or r["pop_max"] is None:
            continue
        buckets[int(r["ppltn_time"][11:13])].append((r["pop_min"] + r["pop_max"]) / 2)
    return {h: round(sum(v) / len(v)) for h, v in sorted(buckets.items())}


def build_insight(area):
    cur = latest_row(area)
    if not cur:
        return None
    tips = []

    # 1) 현재 상태 + 행동 추천
    lvl = cur["congest_lvl"] or "-"
    advice = {
        "여유": "지금 방문하기 좋아요. 대기 없이 이동할 수 있어요.",
        "보통": "무난한 수준이에요. 이동에 큰 불편은 없어요.",
        "약간 붐빔": "사람이 꽤 많아요. 가능하면 동선을 짧게 잡아 보세요.",
        "붐빔": "매우 붐벼요. 방문을 미루거나 대체 장소를 고려해 보세요.",
    }.get(lvl, "")
    tips.append({"title": f"현재 {lvl}", "text": advice})

    # 2) 최근 추세 (최근 3개 vs 직전 3개 평균)
    hist = history_rows(area, 6)
    mids = [h["pop_mid"] for h in hist if h["pop_mid"] is not None]
    trend = "unknown"
    if len(mids) >= 4:
        k = len(mids) // 2
        prev, recent = sum(mids[:k]) / k, sum(mids[k:]) / (len(mids) - k)
        diff = (recent - prev) / prev * 100 if prev else 0
        if diff > 5:
            trend, txt = "up", f"최근 1시간 사이 인구가 약 {diff:.0f}% 늘고 있어요."
        elif diff < -5:
            trend, txt = "down", f"최근 1시간 사이 인구가 약 {abs(diff):.0f}% 줄고 있어요."
        else:
            trend, txt = "flat", "최근 1시간 동안 비슷한 수준을 유지하고 있어요."
        tips.append({"title": "혼잡 추세", "text": txt})

    # 3) 예측 데이터 기반 '가장 한산한 시간'
    fc = [f for f in cur["forecast"] if f["min"] is not None and f["max"] is not None]
    if fc:
        best = min(fc, key=lambda f: f["min"] + f["max"])
        worst = max(fc, key=lambda f: f["min"] + f["max"])
        tips.append({"title": "오늘 예측",
                     "text": f"{best['time'][11:16]} 무렵이 가장 한산({best['lvl']})하고, "
                             f"{worst['time'][11:16]} 무렵이 가장 붐빌({worst['lvl']}) 전망이에요."})

    # 4) 누적 수집 데이터 기반 시간대 패턴
    pattern = hourly_pattern(area)
    if len(pattern) >= 6:
        qh = min(pattern, key=pattern.get)
        ph = max(pattern, key=pattern.get)
        tips.append({"title": "수집 데이터 패턴",
                     "text": f"지금까지 수집한 데이터 기준 {qh}시대가 가장 한산하고 {ph}시대가 가장 붐벼요."})

    # 5) 주 이용층
    ages = cur["age_rates"]
    if ages and max(ages) > 0:
        top = AGE_LABELS[ages.index(max(ages))]
        gender = "여성" if (cur["female_rate"] or 0) > (cur["male_rate"] or 0) else "남성"
        tips.append({"title": "주요 방문층",
                     "text": f"{top} {gender} 비중이 높아요. (상주 {cur['resnt_rate']}% / 비상주 {cur['non_resnt_rate']}%)"})

    # 6) 날씨 연계
    if cur["temp"] is not None:
        tips.append({"title": "현재 기온",
                     "text": f"{cur['temp']}℃ {cur['weather_msg'] or ''}".strip()})

    return {"current": cur, "tips": tips, "trend": trend,
            "hourly": [{"hour": h, "avg": v} for h, v in pattern.items()]}


# ───────────────────────── 라우트 ─────────────────────────
@app.route("/")
def index():
    return render_template("index.html", areas=AREAS, interval=INTERVAL_SEC)


@app.route("/api/areas")
def api_areas():
    return jsonify(AREAS)


@app.route("/api/current")
def api_current():
    area = request.args.get("area", AREAS[0])
    if area not in AREAS:
        return jsonify({"error": "unknown area"}), 404
    data = build_insight(area)
    if not data:
        return jsonify({"error": "no data yet"}), 202
    return jsonify(data)


@app.route("/api/history")
def api_history():
    area = request.args.get("area", AREAS[0])
    try:
        hours = max(1, min(int(request.args.get("hours", 6)), 72))
    except (TypeError, ValueError):
        hours = 6
    if area not in AREAS:
        return jsonify({"error": "unknown area"}), 404
    return jsonify(history_rows(area, hours * 6))


@app.route("/api/overview")
def api_overview():
    out = []
    for a in AREAS:
        r = latest_row(a)
        if r:
            out.append({"area": a, "lvl": r["congest_lvl"], "pop_min": r["pop_min"],
                        "pop_max": r["pop_max"], "pop_mid": r["pop_mid"],
                        "time": r["ppltn_time"]})
    out.sort(key=lambda x: x["pop_mid"] or 0, reverse=True)
    return jsonify(out)


@app.route("/health")
def health():
    return "ok"


init_db()
if os.environ.get("START_COLLECTOR", "1") == "1" and API_KEY:
    threading.Thread(target=collector_loop, daemon=True).start()
elif not API_KEY:
    logging.warning("SEOUL_API_KEY 가 설정되지 않아 수집을 시작하지 않습니다.")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
