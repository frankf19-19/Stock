# -*- coding: utf-8 -*-
"""
update_data.py v4 — 三力選股儀表板(全市場版)
涵蓋:台股全部上市+上櫃(約1,800檔)+ 美股 S&P 500 全成分股(約500檔)
產業:台股用證交所官方「產業別」、美股用 GICS 分類
輸出:data.json(清單+評分+訊號)、k/*.json(K線分片)、c/*.json(籌碼歷史分片:法人65日/大戶26週/營收13月)

★ 全部免費、不需任何註冊或 token。資料來源:
  台股公司名單/產業別: 證交所+櫃買 OpenAPI 公司基本資料
  台股整市場日行情:     證交所 MI_INDEX + 櫃買日行情表(一天一次呼叫,K線逐日累積)
  月營收:               證交所/櫃買 月營收彙總表
  三大法人:             證交所 T86 + 櫃買法人日報表(近5交易日)
  400張大戶:            集保 TDCC 開放資料;週變化與上一版比對
  美股名單/產業:        S&P 500 成分股開放清單(GICS)
  美股價格:             Yahoo 批次下載 → Stooq 備援

第一次執行會回補約 130 個交易日的 K 線(約 10~15 分鐘),之後每天只補新的一天。
"""
import json, os, re, time, glob, subprocess, datetime as dt
from io import StringIO
import requests
import pandas as pd
from financial_integrity import cashflow_ttm, aligned_income, financial_retry_due

TODAY = (dt.datetime.utcnow() + dt.timedelta(hours=8)).date()   # r1128:台北日期(GitHub 機器是 UTC;台北 00:00~08:00 跑的班原本會標成前一天)
UA = {"User-Agent": "Mozilla/5.0"}
K_DIR = "k"
KEEP_BARS = 780        # r646:日K保留 780 個交易日(約三年)——週K「全部」才有縱深;回補引擎逐日磨深

# ── 籌碼歷史(v5 新增):法人逐日 / 大戶逐週 / 營收逐月,分片存 c/*.json ──
C_DIR = "c"            # 籌碼歷史分片資料夾
CHIP_DAYS = 390        # r646:法人買賣超保留 390 個交易日(約一年半,逐日累積加深)
BIG_WEEKS = 52         # 400張大戶保留 52 週(約一年)
REV_MONTHS = 40        # 月營收保留 40 個月(三年以上年增趨勢)
CRED_DAYS = 130        # 融資/融券/借券賣出餘額 逐日保留 130 個交易日
CHIP_BACKFILL = 300    # 單次執行最多回補幾個交易日的法人資料(一年份一次跑滿,約 10~12 分鐘)

# ── 台股官方產業別代碼(t187ap03 若回傳代碼時使用)──
TW_IND = {"01":"水泥工業","02":"食品工業","03":"塑膠工業","04":"紡織纖維","05":"電機機械",
 "06":"電器電纜","08":"玻璃陶瓷","09":"造紙工業","10":"鋼鐵工業","11":"橡膠工業",
 "12":"汽車工業","14":"建材營造","15":"航運業","16":"觀光餐旅","17":"金融保險",
 "18":"貿易百貨","19":"綜合","20":"其他","21":"化學工業","22":"生技醫療",
 "23":"油電燃氣","24":"半導體業","25":"電腦及週邊設備業","26":"光電業","27":"通信網路業",
 "28":"電子零組件業","29":"電子通路業","30":"資訊服務業","31":"其他電子業",
 "32":"文化創意業","33":"農業科技","34":"電子商務","35":"綠能環保","36":"數位雲端",
 "37":"運動休閒","38":"居家生活"}
GICS_ZH = {"Information Technology":"美股·資訊科技","Communication Services":"美股·通訊服務",
 "Consumer Discretionary":"美股·非必需消費","Consumer Staples":"美股·必需消費",
 "Energy":"美股·能源","Financials":"美股·金融","Health Care":"美股·醫療保健",
 "Industrials":"美股·工業","Materials":"美股·原物料","Real Estate":"美股·房地產",
 "Utilities":"美股·公用事業"}

# ── 精選投資論點(這些代號的個股頁會顯示;其餘顯示產業與數據)──
THESIS = {
 "2330":"護城河最深的 AI 核心持股:先進製程近乎獨占+CoWoS 瓶頸在手,是台股景氣的領先指標。",
 "2382":"AI 伺服器 ODM 龍頭,機櫃級整合與液冷導入拉升單櫃價值,看點在毛利率能否走升。",
 "6669":"直供 CSP 的白牌模式成長斜率最陡,但客戶集中、波動大,適合拉回分批。",
 "2317":"AI 伺服器代工市占最大,GB 機櫃主力組裝廠,估值低於同業、屬防禦型 AI 部位。",
 "3081":"1.6T/CPO 上游雷射磊晶卡位股,題材與基本面銜接中,籌碼與量能為操作主軸。",
 "3363":"CPO 供應鏈 FAU 寡佔者,滲透率自低基期起漲的高純度標的,倉位宜控。",
 "2383":"M8 以上高階 CCL 幾乎獨供,AI 板材升級最大受惠者,三力俱佳的攻擊核心。",
 "6213":"CCL 二線補漲邏輯:估值低於龍頭、高階佔比爬升,適合作衛星配置。",
 "1815":"Low-Dk 玻纖布漲價循環高 Beta 代表,務必設好停損停利紀律。",
 "8358":"HVLP 高階銅箔國產替代+漲價雙題材,波動大、順勢操作。",
 "3711":"OSAT 龍頭吃下 CoWoS 委外與測試外溢訂單,先進封裝題材的穩健打法。",
 "3661":"ASIC 設計服務純度最高,長線案量邏輯未變,留意估值消化與籌碼變化。",
 "5274":"伺服器 BMC 近乎獨占,高毛利+高市占,是 AI 伺服器出貨量的純度指標。",
 "8299":"NAND 漲價循環+企業級 SSD 放量,循環股操作紀律優先。",
 "2408":"純 DRAM 循環股,HBM 排擠讓傳統 DRAM 緊俏;循環股買在虧損、賣在大賺。",
 "3017":"氣冷+液冷雙吃的散熱龍頭,液冷滲透率爬升期能見度高,攻守兼備。",
 "2308":"AI 電源架構升級(800V HVDC)最大市值受惠者,兼具流動性與題材純度。",
 "1519":"AI 用電荒+電網汰換的長線訂單型公司,確定性高,適合作組合穩定器。",
 "3665":"GB 機櫃銅纜線束含量倍增的直接受惠者,資料中心+車用雙引擎,成長品質佳。",
 "3533":"CPU Socket 與高速連接器寡佔,伺服器平台升級即漲價,長線績優成長股。",
 "2059":"伺服器滑軌獨佔級供應商,機櫃出貨量的直接函數,高毛利隱形冠軍。",
 "NVDA":"整條 AI 供應鏈的定價者,財測直接決定台鏈拉貨力道。",
 "AVGO":"自研 ASIC 趨勢最大贏家,與世芯、創意邏輯互為印證。",
 "MU":"HBM 三強之一,記憶體漲價循環的美股直接對照。",
 "TSM":"美元部位持有台積電的工具,ADR 溢價率是外資熱度溫度計。",
 "MSFT":"AI 商業化最完整的雲端巨頭,Azure+Copilot 是 AI 變現速度的風向球。",
 "VRT":"資料中心電力+液冷系統整合商,驗證台股散熱、重電族群趨勢。",
 "ANET":"AI 資料中心交換器龍頭,800G 放量直接對應台股 CCL/光通訊景氣。",
}

def clamp(x, lo=0, hi=100): return int(max(lo, min(hi, round(x))))
def pct(a, b): return (a - b) / b * 100 if b else 0.0
def numf(s):
    try:
        v = str(s).replace(",", "").strip()
        return None if v in ("", "--", "-", "N/A", "nan") else float(v)
    except ValueError:
        return None

def get_json(url, params=None, timeout=30, tries=3):
    """官方站(證交所/櫃買)對雲端 IP 常間歇回傳 HTML 錯誤頁,造成 json() 直接爆
       'Expecting value: line 1 column 1' 而整批資料掉光 → 加重試與退避。"""
    last = None
    for i in range(tries):
        try:
            return requests.get(url, params=params, headers=UA, timeout=timeout).json()
        except Exception as e:
            last = e
            if i < tries - 1:
                time.sleep(1.5 * (i + 1))
    raise last

def _pick(fields, *needles):
    for i, f in enumerate(fields):
        if all(n in str(f) for n in needles): return i
    return None

# ═══════════════ 名單:台股全上市上櫃 + S&P 500 ═══════════════
def fetch_tw_companies():
    """主要來源:GitHub 開放資料集(twstock codes,含產業別);備援:官方 OpenAPI。
    註:證交所/櫃買官方 API 會封鎖海外雲端 IP,GitHub Actions 機房常被擋。"""
    out = []
    for url, ex in (("https://raw.githubusercontent.com/mlouielu/twstock/master/twstock/codes/twse_equities.csv", "tse"),
                    ("https://raw.githubusercontent.com/mlouielu/twstock/master/twstock/codes/tpex_equities.csv", "otc")):
        try:
            df = pd.read_csv(StringIO(requests.get(url, headers=UA, timeout=40).text))
            df = df[df["type"].isin(["股票", "ETF"])]
            n = n_etf = 0
            import re as _re
            for _, r in df.iterrows():
                sid = str(r["code"]).strip().upper()
                is_etf = str(r["type"]).strip() == "ETF"
                if is_etf:
                    if not _re.fullmatch(r"\d{4,6}[A-Z]?", sid): continue
                else:
                    if not (sid.isdigit() and len(sid) == 4): continue
                grp = str(r.get("group", "")).strip()
                rec = {"id": sid, "name": str(r["name"]).strip(),
                       "full": str(r["name"]).strip(),
                       "market": "TW", "ex": ex,
                       "sector": "ETF" if is_etf else (grp if grp and grp != "nan" else "未分類")}
                if is_etf:
                    rec["etf"] = 1
                    rec["sub"] = ("active" if sid.endswith("A") else
                                  "lev" if sid[-1] in "LR" else
                                  "bond" if sid.endswith("B") else "std")
                    n_etf += 1
                out.append(rec); n += 1
            print(f"    含 ETF {n_etf} 檔")
            print(f"  {'上市' if ex=='tse' else '上櫃'}(開放資料集):{n} 檔")
        except Exception as e:
            print(f"  [warn] 名單資料集 {ex}: {e}")
    if len(out) > 500:
        return out
    # 備援:官方 OpenAPI(在台灣本機執行時可用)
    print("  → 改用官方 OpenAPI 名單")
    out = []
    for url, ex in (("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", "tse"),
                    ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O", "otc")):
        try:
            arr = get_json(url, timeout=60)
            keys = list(arr[0].keys())
            k_id  = next((k for k in keys if "代號" in k), None)
            k_ab  = next((k for k in keys if "簡稱" in k), None)
            k_ind = next((k for k in keys if "產業" in k), None)
            for r in arr:
                sid = str(r.get(k_id, "")).strip()
                if not (sid.isdigit() and len(sid) == 4): continue
                ind = str(r.get(k_ind, "")).strip()
                out.append({"id": sid, "name": str(r.get(k_ab, sid)).strip(),
                            "full": str(r.get(k_ab, sid)).strip(), "market": "TW", "ex": ex,
                            "sector": TW_IND.get(ind, ind if ind else "未分類")})
        except Exception as e:
            print(f"  [warn] 官方名單 {ex}: {e}")
    return out

def fetch_us_companies():
    url = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
    df = pd.read_csv(StringIO(requests.get(url, headers=UA, timeout=30).text))
    out = []
    for _, r in df.iterrows():
        sym = str(r["Symbol"]).strip().replace(".", "-")
        out.append({"id": sym, "name": str(r["Security"]),
                    "full": f'{r["Security"]}|{r["GICS Sub-Industry"]}',
                    "market": "US", "ex": "us",
                    "sector": GICS_ZH.get(str(r["GICS Sector"]).strip(), "美股·其他")})
    # 補充:台廠 ADR + 費半非 S&P500 成分 + 重點外籍半導體(S&P500 名單天生沒有外國公司)
    EXTRA_US = [
        ("TSM",  "台積電 ADR",       "美股·資訊科技"),
        ("UMC",  "聯電 ADR",         "美股·資訊科技"),
        ("ASX",  "日月光 ADR",       "美股·資訊科技"),
        ("CHT",  "中華電信 ADR",     "美股·通訊服務"),
        ("HIMX", "奇景光電 ADR",     "美股·資訊科技"),
        ("SIMO", "慧榮科技 ADR",     "美股·資訊科技"),
        ("ASML", "ASML 艾司摩爾",    "美股·資訊科技"),
        ("ARM",  "Arm Holdings",     "美股·資訊科技"),
        ("GFS",  "GlobalFoundries",  "美股·資訊科技"),
        ("STM",  "意法半導體",       "美股·資訊科技"),
        ("AMKR", "Amkor 艾克爾",     "美股·資訊科技"),
        ("ONTO", "Onto Innovation",  "美股·資訊科技"),
        ("LSCC", "Lattice 萊迪思",   "美股·資訊科技"),
        ("ALAB", "Astera Labs",      "美股·資訊科技"),
        ("CRDO", "Credo",            "美股·資訊科技"),
        ("RMBS", "Rambus",           "美股·資訊科技"),
        ("MSTR", "MicroStrategy",    "美股·資訊科技"),
        ("IONQ", "IonQ 量子運算",    "美股·資訊科技"),
    ]
    have = {o["id"] for o in out}
    added = 0
    for sym, nm, sec in EXTRA_US:
        if sym not in have:
            out.append({"id": sym, "name": nm, "full": nm,
                        "market": "US", "ex": "us", "sector": sec})
            added += 1
    print(f"  S&P 500 成分股:{len(out)-added} 檔 + 補充 {added} 檔(台廠ADR/費半/外籍半導體)")
    return out

# ═══════════════ K線分片存取 ═══════════════
US_ETFS = [("SPY","SPDR 標普500"),("QQQ","Invesco 那斯達克100"),("VOO","Vanguard 標普500"),
    ("VTI","Vanguard 全市場"),("DIA","道瓊工業"),("IWM","羅素2000"),("SMH","VanEck 半導體"),
    ("SOXX","iShares 半導體"),("XLK","科技類股"),("XLF","金融類股"),("XLE","能源類股"),
    ("TLT","20年+美債"),("GLD","黃金"),("ARKK","ARK 創新"),("SCHD","Schwab 高股息"),
    ("JEPI","JPMorgan 收益"),("VT","Vanguard 全球"),("EEM","新興市場")]
def add_us_etfs(out):
    for sid, nm in US_ETFS:
        out.append({"id": sid, "name": nm, "full": nm, "market": "US", "ex": "us",
                    "sector": "ETF", "etf": 1, "sub": "us"})
    print(f"  美股 ETF:{len(US_ETFS)} 檔")
    return out

SKIP_SHARDS = {"index.json", "meta.json", "diag.json"}   # diag.json 曾被孤兒清除誤刪(寫入後 1 秒被 sweep 掃掉)

def tw_shard_key(sid):
    """台股分片鍵:一般取代號前兩碼;00 開頭(ETF 大宗,331 檔)再細一碼,
       避免單一分片膨脹到手機載不動(補滿一年 K 後,舊的單碼分片已達 2.4~4.5MB)。"""
    return sid[:3] if sid[:2] == "00" else sid[:2]

def shard_name(s):
    return (f"tw{tw_shard_key(s['id'])}.json" if s["market"] == "TW"
            else f"us_{s['id'][0].lower()}.json")

def _write_index(dirname, names):
    """輸出分片索引,讓前端不必猜檔名(也才有辦法改變分片粒度而不寫死迴圈)。"""
    tmp = os.path.join(dirname, "index.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sorted(names), f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, os.path.join(dirname, "index.json"))

def _sweep_orphans(dirname, keep):
    """刪除已不再產生的舊分片(例如改粒度前的 tw0~tw9),否則前端會讀到過期資料。"""
    gone = 0
    for fp in glob.glob(os.path.join(dirname, "*.json")):
        fn = os.path.basename(fp)
        if fn in SKIP_SHARDS or fn in keep: continue
        try:
            os.remove(fp); gone += 1
        except Exception:
            pass
    if gone: print(f"  清除舊分片:{dirname}/ 移除 {gone} 個過期檔")

BAD_SHARDS = set()   # 讀取失敗的 K 線分片:本輪一律不覆寫,避免整批歷史被歸零

def load_hist():
    hist = {}
    for fp in glob.glob(os.path.join(K_DIR, "*.json")):
        fn = os.path.basename(fp)
        if fn in SKIP_SHARDS: continue
        try:
            with open(fp, encoding="utf-8") as f:
                obj = json.load(f)
            if not isinstance(obj, dict) or not obj:
                raise ValueError("內容為空或格式不符")
            hist.update(obj)
        except Exception as e:
            BAD_SHARDS.add(fn)
            print(f"  [ERROR] K 線分片讀取失敗 {fn}: {e} → 本輪保留原檔,不覆寫")
    print(f"  既有 K 線:{len(hist)} 檔"
          + (f"(壞檔 {len(BAD_SHARDS)} 個:{sorted(BAD_SHARDS)})" if BAD_SHARDS else ""))
    return hist

def save_hist(hist, comps):
    """寫出分片前設兩道防線:①上輪讀壞的檔不覆寫 ②新檔 K 棒總數暴跌(<舊檔六成)判定異常保留舊檔。
       兩者都是為了防止「歷史被歸零 → 全市場評分掉回 50 分」重演。"""
    os.makedirs(K_DIR, exist_ok=True)
    shards = {}
    by_id = {c["id"]: c for c in comps}
    for sid, v in hist.items():
        c = by_id.get(sid)
        if not c: continue
        shards.setdefault(shard_name(c), {})[sid] = v
    wrote = kept = 0
    for fn, obj in shards.items():
        fp = os.path.join(K_DIR, fn)
        if fn in BAD_SHARDS:
            print(f"  [守門] {fn}:本輪讀取失敗,保留原檔"); kept += 1; continue
        new_bars = sum(len(v.get("d") or []) for v in obj.values())
        old_bars = 0
        if os.path.exists(fp):
            try:
                with open(fp, encoding="utf-8") as f: _o = json.load(f)
                old_bars = sum(len(v.get("d") or []) for v in _o.values())
            except Exception:
                old_bars = 0
        if old_bars and new_bars < old_bars * 0.6:
            print(f"  [守門] {fn}:新資料僅 {new_bars} 根 K < 舊檔 {old_bars} 根的六成,判定異常,保留舊檔")
            kept += 1; continue
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, fp)          # 原子寫入:中途被中斷也不會留下半截檔
        wrote += 1
    _sweep_orphans(K_DIR, set(shards) | BAD_SHARDS)
    _write_index(K_DIR, list(shards))
    big = max((os.path.getsize(os.path.join(K_DIR, fn)) for fn in shards), default=0)
    print(f"  K 線分片:寫出 {wrote} 個檔案(最大 {big//1024} KB)"
          + (f"(保留 {kept} 個)" if kept else ""))

def append_bar(hist, sid, date, o, h, l, c, v):
    e = hist.setdefault(sid, {"d": [], "o": []})
    if e["d"] and date <= e["d"][-1]: return
    e["d"].append(date); e["o"].append([o, h, l, c, v])
    if len(e["d"]) > KEEP_BARS:
        e["d"] = e["d"][-KEEP_BARS:]; e["o"] = e["o"][-KEEP_BARS:]

# ═══════════════ 籌碼歷史分片(法人日資料 / 大戶週資料 / 月營收)═══════════════
# 每檔結構:{"d":[日期],"f":[外資張],"t":[投信張],"g":[自營張],
#            "bd":[大戶週日期],"bp":[大戶持股%],
#            "rm":[營收年月],"ry":[YoY%],"ra":[當月營收(千元)]}
BAD_CHIPS = set()

GH_REPO = os.environ.get("GITHUB_REPOSITORY") or "frankf19-19/Stock"
def _gh_headers():
    h = {"Accept": "application/vnd.github+json", "User-Agent": "kyansuo-repair"}
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok: h["Authorization"] = f"Bearer {tok}"
    return h

def _gh_path_commits(path, n=100):
    """r876:某檔案的歷史 commit sha(新→舊),最多 n 筆(runner 是淺 checkout,git log 看不到歷史,改走 API);r878:可分頁到 n>100"""
    out = []
    try:
        page = 1
        while len(out) < n and page <= 6:
            r = requests.get(f"https://api.github.com/repos/{GH_REPO}/commits",
                             params={"path": path, "per_page": min(100, n - len(out)), "page": page},
                             headers=_gh_headers(), timeout=30)
            if r.status_code != 200: break
            js = r.json()
            if not js: break
            out += [c["sha"] for c in js]
            if len(js) < 100: break
            page += 1
    except Exception:
        pass
    return out[:n]

def _gh_raw_json(sha, path):
    try:
        r = requests.get(f"https://raw.githubusercontent.com/{GH_REPO}/{sha}/{path}", timeout=60)
        if r.status_code != 200: return None
        return r.json()
    except Exception:
        return None

def _shard_median_days(obj):
    a = sorted(len((e or {}).get("d") or []) for e in obj.values() if isinstance(e, dict))
    return a[len(a) // 2] if a else 0

def repair_short_shards(chips, min_days=None):
    """r876:法人分片被撞壞/截斷 → 從 GitHub 歷史找該片最後一版完整的(中位數 ≥300 天),
       與現況合併(舊完整日資料 ∪ 新日資料;其他欄位以現況為主),直接把 chips 修好。
       每片最多探 8~15 個歷史版本;找不到就留給 r874 的重抓機制。"""
    min_days = min_days or int(CHIP_DAYS * 0.5)
    by_shard = {}
    for sid, e in chips.items():
        by_shard.setdefault(f"tw{tw_shard_key(sid)}.json", []).append(sid)
    fixed_stocks = fixed_shards = 0
    for fn, sids in sorted(by_shard.items()):
        lens = sorted(len((chips[s].get("d") or [])) for s in sids)
        med = lens[len(lens) // 2] if lens else 0
        if med >= min_days: continue
        path = f"{C_DIR}/{fn}"
        shas = _gh_path_commits(path, 400)                  # r878:往回最多 400 版(約一個月的更新)
        if not shas: print(f"  [修復] {fn}:抓不到歷史(API),略過"); continue
        good = None
        probe = [i for i in (0, 3, 8, 15, 25, 40, 60, 90, 130, 180, 240, 300, 360, 399) if i < len(shas)]
        hit = -1
        for i in probe:
            j = _gh_raw_json(shas[i], path)
            if j and _shard_median_days(j) >= 300: hit, good = i, j; break
        if good is None:
            print(f"  [修復] {fn}:近 {len(shas)} 版都不完整(中位 {med} 天),留給重抓"); continue
        # 往回找到更新的一版完整的
        lo = probe[probe.index(hit) - 1] if probe.index(hit) > 0 else -1
        for i in range(hit - 1, lo, -1):
            j = _gh_raw_json(shas[i], path)
            if j and _shard_median_days(j) >= 300: good = j
            else: break
        n = 0
        for sid, o in good.items():
            if not isinstance(o, dict): continue
            c = chips.get(sid) or {}
            m = {}
            for i, d in enumerate(o.get("d") or []): m[d] = [(o.get("f") or [None]*99)[i] if i < len(o.get("f") or []) else None,
                                                          (o.get("t") or [])[i] if i < len(o.get("t") or []) else None,
                                                          (o.get("g") or [])[i] if i < len(o.get("g") or []) else None]
            for i, d in enumerate(c.get("d") or []): m[d] = [(c.get("f") or [])[i] if i < len(c.get("f") or []) else None,
                                                          (c.get("t") or [])[i] if i < len(c.get("t") or []) else None,
                                                          (c.get("g") or [])[i] if i < len(c.get("g") or []) else None]
            ds = sorted(m)[-CHIP_DAYS:]
            if len(ds) <= len(c.get("d") or []): continue
            e = dict(o); e.update(c)                      # 其他欄位以現況為主,缺的補舊版
            e["d"] = ds; e["f"] = [m[x][0] for x in ds]; e["t"] = [m[x][1] for x in ds]; e["g"] = [m[x][2] for x in ds]
            chips[sid] = e; n += 1
        if n:
            fixed_stocks += n; fixed_shards += 1
            print(f"  [修復] {fn}:從歷史復原 {n} 檔(中位 {med} → {_shard_median_days({s: chips[s] for s in sids})} 天)")
    if fixed_shards: print(f"  [修復] 共 {fixed_shards} 片 / {fixed_stocks} 檔法人歷史復原完成")
    return fixed_stocks

def _restore_from_git(fp, depth=40):
    """r875:從 git 歷史往回找最近一版可解析的 JSON,寫回磁碟並回傳物件;找不到回 None。"""
    try:                                                   # r876:runner 是淺 checkout → 先走 GitHub API
        for sha in _gh_path_commits(fp, depth):
            obj = _gh_raw_json(sha, fp)
            if isinstance(obj, dict) and obj:
                tmp = fp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, fp)
                return obj
    except Exception as ex:
        print(f"  [復原:API 失敗] {fp}: {ex}")
    try:
        shas = subprocess.run(["git", "log", "-n", str(depth), "--format=%H", "--", fp],
                              capture_output=True, text=True, timeout=60).stdout.split()
        for sha in shas:
            r = subprocess.run(["git", "show", f"{sha}:{fp}"], capture_output=True, text=True, timeout=120)
            if r.returncode != 0 or not r.stdout.strip(): continue
            try:
                obj = json.loads(r.stdout)
            except Exception:
                continue
            if isinstance(obj, dict) and obj:
                tmp = fp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f: f.write(r.stdout)
                os.replace(tmp, fp)
                return obj
    except Exception as ex:
        print(f"  [復原失敗] {fp}: {ex}")
    return None


def load_chips():
    chips, meta = {}, {"dates": []}
    for fp in glob.glob(os.path.join(C_DIR, "*.json")):
        fn = os.path.basename(fp)
        if fn in SKIP_SHARDS and fn != "meta.json": continue   # r619:diag.json/index.json 不是分片——r613 讓 diag 存活後,舊寫法把它吃進 chips 導致整輪崩潰
        try:
            with open(fp, encoding="utf-8") as f:
                obj = json.load(f)
            if not isinstance(obj, dict) or not obj:
                raise ValueError("內容為空或格式不符")
            if fn == "meta.json": meta = obj
            else: chips.update({k: v for k, v in obj.items()
                                if isinstance(v, dict)})       # 硬防線:非 dict 的值一律不收,任何雜檔都毒不到 chips
        except Exception as e:
            # r875:分片壞掉 → 先從 git 歷史找最近一版可解析的復原回來(永遠不砍資料)
            restored = _restore_from_git(fp)
            if restored is not None:
                try:
                    if fn == "meta.json": meta = restored
                    else: chips.update({k: v for k, v in restored.items() if isinstance(v, dict)})
                    print(f"  [復原] {fn} 損毀({str(e)[:40]}),已從 git 歷史復原")
                    continue
                except Exception: pass
            if fn != "meta.json": BAD_CHIPS.add(fn)
            print(f"  [ERROR] 無法讀取分片 {fn}: {e} → 略過此分片,不覆寫")
    nd = sum(1 for v in chips.values() if isinstance(v, dict) and v.get("d"))
    print(f"  既有籌碼歷史:{len(chips)} 檔、meta 記錄 {len(meta.get('dates', []))} 個交易日"
          f"(分片內有法人日資料者 {nd} 檔)"
          + (f"、壞檔 {sorted(BAD_CHIPS)}" if BAD_CHIPS else ""))
    return chips, meta

def compact_chips(chips):
    """數值瘦身:YoY/三率原樣存會留下 16 位小數(例:59.590900789853706),
       整個 c/ 分片因此無謂膨脹一成以上,手機端載入更容易逾時。"""
    n = 0
    for e in chips.values():
        for k in ("ry", "gm", "om", "nm", "qr", "bp"):
            a = e.get(k)
            if isinstance(a, list):
                for i, v in enumerate(a):
                    if isinstance(v, float) and round(v, 2) != v:
                        a[i] = round(v, 2); n += 1
        a = e.get("ra")
        if isinstance(a, list):
            for i, v in enumerate(a):
                if isinstance(v, float):
                    a[i] = int(round(v)); n += 1
    if n: print(f"  數值瘦身:壓縮 {n} 個高精度浮點數")

def save_chips(chips, meta, comps):
    """與 K 線分片同樣的兩道防線,避免籌碼歷史再次被整批歸零。"""
    compact_chips(chips)
    os.makedirs(C_DIR, exist_ok=True)
    tw_ids = {c["id"] for c in comps if c["market"] == "TW"}
    shards = {}
    for sid, v in chips.items():
        if sid not in tw_ids: continue
        shards.setdefault(f"tw{tw_shard_key(sid)}.json", {})[sid] = v
    wrote = kept = 0
    for fn, obj in shards.items():
        fp = os.path.join(C_DIR, fn)
        if fn in BAD_CHIPS:
            print(f"  [守門] {fn}:本輪讀取失敗,保留原檔"); kept += 1; continue
        new_n = sum(len(v.get("d") or []) for v in obj.values())
        old_n = 0
        if os.path.exists(fp):
            try:
                with open(fp, encoding="utf-8") as f: _o = json.load(f)
                old_n = sum(len(v.get("d") or []) for v in _o.values())
            except Exception:
                old_n = 0
        if old_n and new_n < old_n * 0.6:
            print(f"  [守門] {fn}:新資料僅 {new_n} 筆法人日 < 舊檔 {old_n} 的六成,判定異常,保留舊檔")
            kept += 1; continue
        # r875:逐檔保護——任何一檔的日資料從 ≥30 天掉到不足一半,整片不寫(資料只能增加不能減少)
        try:
            shrink = [sid for sid, ov in (_o.items() if old_n else []) if len(ov.get("d") or []) >= 30
                      and len((obj.get(sid) or {}).get("d") or []) < len(ov.get("d") or []) * 0.5]
        except Exception: shrink = []
        if shrink:
            print(f"  [守門] {fn}:{len(shrink)} 檔日資料縮水(如 {shrink[:3]}),不覆寫")
            kept += 1; continue
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, fp)
        wrote += 1
    tmp = os.path.join(C_DIR, "meta.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(C_DIR, "meta.json"))
    _sweep_orphans(C_DIR, set(shards) | BAD_CHIPS)
    _write_index(C_DIR, list(shards))
    big = max((os.path.getsize(os.path.join(C_DIR, fn)) for fn in shards), default=0)
    print(f"  籌碼分片:寫出 {wrote} 個檔案(最大 {big//1024} KB)"
          + (f"(保留 {kept} 個)" if kept else ""))

def fetch_inst_day(d):
    """抓單一交易日全市場三大法人買賣超(單位:張)。回傳 {sid:[外資,投信,自營]};非交易日回 None。"""
    ds = d.strftime("%Y%m%d")
    day = {}
    try:
        j = get_json("https://www.twse.com.tw/rwd/zh/fund/T86",
                     {"date": ds, "selectType": "ALLBUT0999", "response": "json"})
    except Exception as e:
        print(f"  [warn] T86 {ds}: {e}"); return None
    if j.get("stat") != "OK" or not j.get("data"): return None
    flds = j["fields"]
    i_id = _pick(flds, "證券代號")
    i_f  = _pick(flds, "外陸資買賣超", "不含")
    if i_f is None: i_f = _pick(flds, "外陸資買賣超")
    i_t  = _pick(flds, "投信買賣超")
    i_g  = next((i for i, f in enumerate(flds) if str(f).strip() == "自營商買賣超股數"), None)
    if i_g is None: i_g = _pick(flds, "自營商買賣超")
    def sh2lot(x): return int(round((x or 0) / 1000))
    for r in j["data"]:
        day[str(r[i_id]).strip()] = [sh2lot(numf(r[i_f])), sh2lot(numf(r[i_t])),
                                     sh2lot(numf(r[i_g])) if i_g is not None else 0]
    otc = _tpex_inst_day(d)
    if otc:
        day.update(otc)
    else:
        print(f"  [warn] 櫃買法人 {ds}:三個來源都沒拿到(上櫃當日法人缺)")
    return day


def _finmind_inst_day(d):
    """r706 FinMind 全市場單日法人(免費層 date-only 查詢;歷史回補的最後備援)。
    回傳 {sid:[外資,投信,自營](張)};失敗回 {}。"""
    try:
        params = {"dataset": "TaiwanStockInstitutionalInvestorsBuySell",
                  "start_date": d.isoformat(), "end_date": d.isoformat()}
        tok = os.environ.get("FINMIND_TOKEN", "")
        if tok: params["token"] = tok
        j = get_json("https://api.finmindtrade.com/api/v4/data", params=params, timeout=60)
        rows = j.get("data") if isinstance(j, dict) else None
        if not rows: return {}
        agg = {}
        for r in rows:
            sid = str(r.get("stock_id", "")).strip().upper()
            if not (2 <= len(sid) <= 6): continue
            nm = str(r.get("name", ""))
            net = (r.get("buy") or 0) - (r.get("sell") or 0)
            a = agg.setdefault(sid, [0.0, 0.0, 0.0])
            if nm == "Foreign_Investor": a[0] += net        # r1128:跟 T86「外陸資(不含外資自營商)」同口徑;原本把外資自營也算進去,備援日跟官方日定義不同
            elif nm == "Investment_Trust": a[1] += net
            elif nm in ("Dealer_self", "Dealer_Hedging"): a[2] += net
        out = {sid: [int(round(v[0] / 1000)), int(round(v[1] / 1000)), int(round(v[2] / 1000))]
               for sid, v in agg.items()}
        if len(out) >= 100:
            print(f"  法人 {d:%Y%m%d}:FinMind 備援 {len(out)} 檔(全市場)")
            return out
        return {}
    except Exception:
        return {}


def _tpex_inst_day(d):
    """r706 上櫃三大法人買賣超(張):openapi 3insti_daily_trading(僅最新交易日,以 Date 欄驗證)
    → 新站 dailyTrade → 舊站 3itrade_hedge(固定欄位+加總自我驗證)→ FinMind(歷史回補備援)。
    r705 稽核(#546 log)發現:tpex 的 www/web 網頁端點在 GitHub IP 全被擋,但 /openapi/v1/ 可通
    (同一班「官方日行情(上櫃)」成功抓了 6100 檔)——所以當日資料改走 openapi,歷史用 FinMind。
    r704 稽核發現:上櫃 880 檔只有 2 檔有法人資料——新站來源長期靜默失敗,籌碼分整個櫃買都是中性,
    外資連買掃描等策略等於漏掉上櫃。回傳 {sid:[外資,投信,自營]};全失敗回 {}。"""
    def sh2lot(x): return int(round((x or 0) / 1000))
    # 來源 0:openapi(只回最新交易日 → 以 Date(民國) 欄位驗證是不是要的那天,不是就跳過)
    try:
        roc_d = f"{d.year - 1911}{d.month:02d}{d.day:02d}"
        arr = get_json("https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading", timeout=50)
        if isinstance(arr, list) and arr:
            norm = lambda k: "".join(str(k).lower().split())
            k0 = {norm(k): k for k in arr[0].keys()}
            kid = k0.get("securitiescompanycode"); kdt = k0.get("date")
            kf = next((v for n, v in k0.items() if n.startswith("foreigninvestorsincludemainlandareainvestors-difference")), None)
            kt = next((v for n, v in k0.items() if n.startswith("securitiesinvestmenttrustcompanies-difference")), None)
            kg = next((v for n, v in k0.items() if n == "dealers-difference"), None)
            if kid and kdt and kf and kt and str(arr[0].get(kdt, "")).strip() == roc_d:
                out = {}
                for r in arr:
                    sid = str(r.get(kid, "")).strip().upper()
                    if not (2 <= len(sid) <= 6): continue
                    f2 = numf(r.get(kf)); t2 = numf(r.get(kt)); g2 = numf(r.get(kg)) if kg else None
                    out[sid] = [sh2lot(f2 or 0), sh2lot(t2 or 0), sh2lot(g2 or 0)]
                if len(out) >= 100:
                    print(f"  櫃買法人 {d:%Y%m%d}:openapi {len(out)} 檔")
                    return out
    except Exception:
        pass
    # 來源 A/B:新站 JSON(參數兩種變體都試)
    # r753:原本用 _pick(fields,"外資","買賣超") 找欄位,但新站的 fields 根本沒有「外資/投信」字樣——
    # 只有重複七組的「買進股數/賣出股數/買賣超股數」,分類寫在合併表頭。_pick 回 None → continue,
    # 於是「請求成功但一筆都不產出」,靜默失敗,上櫃法人歷史因此整段空白(稽核:上櫃 878 檔只有 2 天)。
    # 改為固定欄位(與舊站 3itrade_hedge 同一套版面),並用「外資+投信+自營 ≈ 三大法人合計」逐列自我驗證。
    #   2 外資及陸資(不含外資自營) / 5 外資自營 / 8 外資合計 → 買賣超在 10
    #   11 投信 → 13 ・ 14 自營自行 / 17 自營避險 / 20 自營合計 → 22 ・ 23 三大法人合計
    for params in ({"type": "Daily", "sect": "EW", "date": d.strftime("%Y/%m/%d"), "response": "json"},
                   {"type": "Daily", "sect": "AL", "date": d.strftime("%Y/%m/%d"), "response": "json"}):
        try:
            j2 = get_json("https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade", params, timeout=40)
            if not isinstance(j2, dict): continue
            out, ok_chk, bad_chk = {}, 0, 0
            for tb in (j2.get("tables") or []):
                rows = tb.get("data") or []
                if not rows or len(tb.get("fields") or []) < 24: continue
                for r in rows:
                    if not isinstance(r, (list, tuple)) or len(r) < 24: continue
                    sid = str(r[0]).strip().upper()
                    if not (2 <= len(sid) <= 6): continue
                    f2, t2, g2, tot = numf(r[10]), numf(r[13]), numf(r[22]), numf(r[23])
                    if None in (f2, t2, g2): continue
                    if tot is not None:
                        (ok_chk, bad_chk) = (ok_chk + 1, bad_chk) if abs((f2 + t2 + g2) - tot) <= max(2000, abs(tot) * 0.02) \
                            else (ok_chk, bad_chk + 1)
                    out[sid] = [sh2lot(f2), sh2lot(t2), sh2lot(g2)]
            if len(out) >= 100 and ok_chk >= bad_chk * 3:
                print(f"  櫃買法人 {d:%Y%m%d}:新站 {len(out)} 檔(驗證 {ok_chk}✓/{bad_chk}✗)")
                return out
            if out:
                print(f"  [warn] 櫃買法人 {d:%Y%m%d}:新站欄位驗證失敗({ok_chk}✓/{bad_chk}✗)→ 棄用")
        except Exception:
            pass
    # 來源 C:舊站 3itrade_hedge(無欄位名 → 用固定欄位 + 「外資+投信+自營 ≈ 三大法人合計」抽樣驗證,對不上就放棄)
    try:
        roc = f"{d.year-1911}/{d.month:02d}/{d.day:02d}"
        j3 = get_json("https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php",
                      {"l": "zh-tw", "se": "EW", "t": "D", "d": roc, "o": "json"}, timeout=40)
        rows = (j3.get("aaData") or j3.get("data") or []) if isinstance(j3, dict) else []
        out = {}
        ok_chk = bad_chk = 0
        for r in rows:
            if not isinstance(r, (list, tuple)) or len(r) < 24: continue
            sid = str(r[0]).strip().upper()
            if not (2 <= len(sid) <= 6): continue
            f2, t2, g2, tot = numf(r[10]), numf(r[13]), numf(r[22]), numf(r[23])
            if None in (f2, t2, g2): continue
            if tot is not None:
                (ok_chk, bad_chk) = (ok_chk + 1, bad_chk) if abs((f2 + t2 + g2) - tot) <= max(2000, abs(tot) * 0.02)                     else (ok_chk, bad_chk + 1)
            out[sid] = [sh2lot(f2), sh2lot(t2), sh2lot(g2)]
        if len(out) >= 100 and ok_chk >= bad_chk * 3:
            print(f"  櫃買法人 {d:%Y%m%d}:舊站備援 {len(out)} 檔(驗證 {ok_chk}✓/{bad_chk}✗)")
            return out
        if out:
            print(f"  [warn] 櫃買法人 {d:%Y%m%d}:舊站欄位驗證失敗({ok_chk}✓/{bad_chk}✗)→ 棄用")
    except Exception:
        pass
    # 來源 D:FinMind(歷史日期唯一可靠的備援;openapi 只有最新一天)
    return _finmind_inst_day(d)

def fetch_mkt_day(d):
    """大盤三大法人買賣超金額(億,集中市場 BFI82U)。回傳 [外資,投信,自營] 或 None。"""
    ds = d.strftime("%Y%m%d")
    try:
        j = get_json("https://www.twse.com.tw/rwd/zh/fund/BFI82U",
                     {"dayDate": ds, "type": "day", "response": "json"})
        if j.get("stat") != "OK" or not j.get("data"): return None
        f = t = g = 0.0
        for r in j["data"]:
            name, net = str(r[0]), (numf(r[3]) or 0) / 1e8
            if "外資" in name: f += net
            elif "投信" in name: t += net
            elif "自營" in name: g += net
        return [round(f, 1), round(t, 1), round(g, 1)]
    except Exception as e:
        print(f"  [warn] BFI82U {ds}: {e}")
        return None

def backfill_otc_inst(chips, comps, per_run=10, depth=90):
    """r705:上櫃法人史回補。update_chip_hist 的 have 以「全市場 3 成有資料」判定,
    上市把日期都填成「已有」→ 上櫃整段缺漏永遠不會被重抓。這裡專看上櫃覆蓋率:
    近 depth 個交易日中,上櫃覆蓋 <30% 的日子由新到舊每輪補 per_run 天,兩三天磨完 90 日。"""
    otc_ids = [c["id"] for c in comps if c.get("ex") == "otc" and not c.get("etf")]
    if not otc_ids: return
    ref = None                                     # 交易日曆:拿一檔上市資料最深的當基準
    for sid in ("2330", "2317", "2412", "2454"):
        if (chips.get(sid) or {}).get("d"): ref = chips[sid]["d"]; break
    if not ref: return
    days = ref[-depth:]
    cov = {}
    sample = otc_ids if len(otc_ids) <= 300 else otc_ids[::max(1, len(otc_ids)//300)]
    dset = {sid: set((chips.get(sid) or {}).get("d") or []) for sid in sample}
    for dd in days:
        cov[dd] = sum(1 for sid in sample if dd in dset[sid]) / len(sample)
    want = [dd for dd in reversed(days) if cov[dd] < 0.3][:per_run]
    if not want:
        return
    print(f"  上櫃法人回補:近 {depth} 日缺 {sum(1 for v in cov.values() if v < 0.3)} 天,本輪補 {len(want)} 天")
    got = {}
    for dd in want:
        rows = _tpex_inst_day(dt.date.fromisoformat(dd))
        time.sleep(1.0)
        if rows: got[dd] = rows
    if not got: return
    n_fix = 0
    for sid in otc_ids:
        add = {dd: rows[sid] for dd, rows in got.items() if sid in rows}
        if not add: continue
        e = chips.setdefault(sid, {})
        g_old = e.get("g") or [0] * len(e.get("d", []))
        m = {dd: [e["f"][i], e["t"][i], g_old[i]] for i, dd in enumerate(e.get("d", []))}
        m.update(add)
        ks = sorted(m)[-CHIP_DAYS:]
        e["d"] = ks; e["f"] = [m[k][0] for k in ks]; e["t"] = [m[k][1] for k in ks]; e["g"] = [m[k][2] for k in ks]
        n_fix += 1
    print(f"  上櫃法人回補:寫入 {len(got)} 天 × {n_fix} 檔")


def update_chip_hist(chips, meta):
    """回補/續抓法人逐日資料,累積至 CHIP_DAYS 個交易日。同步累積大盤法人買賣金額(meta['mkt'])。"""
    # ── 自我校正 ──────────────────────────────────────────────
    # meta.json 與 c/tw*.json 是分開的兩份檔;分片被清空而 meta 還記著「已有 260 日」時,
    # 舊寫法 have=meta['dates'] 會判定「不用抓」→ 籌碼歷史永遠回不來(死結)。
    # 這裡改成以「分片裡實際存在的日期」為準:某日至少三成個股有資料才算真的有。
    meta_dates = set(meta.get("dates", []))
    cnt = {}
    for e in chips.values():
        for dd in e.get("d") or []:
            cnt[dd] = cnt.get(dd, 0) + 1
    n_all = max(len(chips), 1)
    real = {dd for dd, c in cnt.items() if c >= n_all * 0.3}
    have = meta_dates & real
    # r874:偵測「部分分片被截斷」——有一批股票深度正常、另一批只剩幾天時,
    #      舊邏輯(看全市場比例)會誤判為已補齊。此時清空 have,強制重抓整段補回去。
    deep = sum(1 for e in chips.values() if len(e.get("d") or []) >= CHIP_DAYS * 0.8)
    short = sum(1 for e in chips.values() if 0 < len(e.get("d") or []) < CHIP_DAYS * 0.5)
    # r899:新上市/新進櫃的股票天生就短,不是被截斷。只有「短的檔數比上次多出一批」才當成截斷事件,
    #      否則每輪都會誤觸發、白白重抓 300 天。
    short_prev = int(meta.get("short_n", short))            # 第一次:以現況為基準,不觸發
    meta["short_n"] = short
    if deep >= 200 and short - short_prev >= max(20, int(len(chips) * 0.01)):
        print(f"  [法人修復] {short} 檔法人歷史被截斷(深度正常 {deep} 檔)→ 先從 GitHub 歷史復原")
        try: repair_short_shards(chips)
        except Exception as ex: print(f"  [修復失敗] {ex}")
        short2 = sum(1 for e in chips.values() if 0 < len(e.get("d") or []) < CHIP_DAYS * 0.5)
        if short2 >= max(20, int(len(chips) * 0.01)):
            print(f"  [法人修復] 仍有 {short2} 檔不足 → 本輪起重抓整段補回")
            have = set()
    if len(have) < len(meta_dates):
        print(f"  [自我校正] meta 記錄 {len(meta_dates)} 個交易日,但分片實際只有 {len(have)} 日"
              f" → 以分片實況為準,重新回補缺漏")
    want, d, walked = [], TODAY, 0
    while walked < 560 and len(want) < CHIP_BACKFILL and (len(have) + len(want)) < CHIP_DAYS + 4:
        if d.weekday() < 5 and d.isoformat() not in have:
            want.append(d)
        d -= dt.timedelta(days=1); walked += 1
    newdays, newmkt = {}, {}
    for d in sorted(want):
        day = fetch_inst_day(d)
        time.sleep(1.2)
        if day:
            iso = d.isoformat()
            newdays[iso] = day
            have.add(iso)
            mk = fetch_mkt_day(d)
            if mk: newmkt[iso] = mk
            time.sleep(1.2)
    if newdays:
        allsids = set()
        for x in newdays.values(): allsids |= set(x)
        for sid in allsids:
            e = chips.setdefault(sid, {})
            g_old = e.get("g") or [0] * len(e.get("d", []))
            m = {dd: [e["f"][i], e["t"][i], g_old[i]] for i, dd in enumerate(e.get("d", []))}
            for dd, day in newdays.items():
                if sid in day: m[dd] = day[sid]
            ds = sorted(m)[-CHIP_DAYS:]
            e["d"] = ds
            e["f"] = [m[x][0] for x in ds]
            e["t"] = [m[x][1] for x in ds]
            e["g"] = [m[x][2] for x in ds]
    # 大盤法人歷史(供首頁總經卡片點入的詳細頁使用)
    mk_old = meta.get("mkt") or {"d": [], "f": [], "t": [], "g": []}
    mm = {dd: [mk_old["f"][i], mk_old["t"][i], mk_old["g"][i]] for i, dd in enumerate(mk_old.get("d", []))}
    mm.update(newmkt)
    mds = sorted(mm)[-CHIP_DAYS:]
    meta["mkt"] = {"d": mds, "f": [mm[x][0] for x in mds],
                   "t": [mm[x][1] for x in mds], "g": [mm[x][2] for x in mds]}
    meta["dates"] = sorted(have)[-CHIP_DAYS:]
    print(f"  法人日資料:本次新增 {len(newdays)} 個交易日,累積 {len(meta['dates'])} 日(大盤金額 {len(mds)} 日)")

def seed_tdcc_history(chips):
    """tdcc.json(v2:每股每週 9 級距)本身就是完整的大戶週歷史,而且有獨立的
       backfill_tdcc 工作流在維護——籌碼分片歸零時,bp/bd 不必等 52 週慢慢長回來,
       直接從 tdcc.json 整段換算 400 張大戶%(前 4 個級距和)回灌即可。"""
    try:
        with open("tdcc.json", encoding="utf-8") as f:
            J = json.load(f)
        if J.get("v") != 2: return
    except Exception:
        return
    dts = [str(x).replace("-", "")[:8] for x in (J.get("d") or [])]
    fixed = 0
    for sid, arr in (J.get("s") or {}).items():
        m = {}
        for i, g in enumerate(arr or []):
            if i >= len(dts) or not g or len(g) < 4: continue
            m[dts[i]] = round(sum(g[:4]), 2)          # L15+L14+L13+L12 = 400張以上
        if not m: continue
        e = chips.setdefault(sid, {})
        bd, bp = e.get("bd") or [], e.get("bp") or []
        for i, dd in enumerate(bd):
            m.setdefault(str(dd), bp[i])              # 已有的週保留(同週以 tdcc.json 為準)
        ks = sorted(m)[-BIG_WEEKS:]
        if len(ks) > len(bd) or ks != [str(x) for x in bd]:   # r1135:倒序/重複也修
            e["bd"], e["bp"] = ks, [m[k] for k in ks]
            fixed += 1
    if fixed:
        print(f"  大戶週回灌:自 tdcc.json 補齊 {fixed} 檔({len(dts)} 週)")

def append_tdcc(chips, tdcc, date):
    """400張大戶週資料:每次執行把最新一週附加進歷史(同週覆蓋)。"""
    if not tdcc or not date: return
    for sid, p in tdcc.items():
        e = chips.setdefault(sid, {})
        bd, bp = e.setdefault("bd", []), e.setdefault("bp", [])
        # r1135:集保偶爾回舊的一週(10/22 15:12 班拿到 10/08 的檔)→ 原本直接 append 在 10/16 後面,序列倒序、
        #   健康度顯示大戶資料停在 10/08 → 改成依週別合併排序(同週覆蓋、舊週不會排到最後)
        m = {str(d_): v for d_, v in zip(bd, bp)}
        m[str(date)] = p
        ks = sorted(m)[-BIG_WEEKS:]
        e["bd"], e["bp"] = ks, [m[k] for k in ks]

def clean_rev(chips):
    """r1061:修正既有月營收——同月重複只留一筆;某月的 YoY 與營收跟上個月完全一樣(舊版 FinMind 備援標錯月)→ 刪掉那個月"""
    n = 0
    for sid, e in chips.items():
        rm = e.get("rm") or []
        if not rm: continue
        ry, ra = e.get("ry") or [], e.get("ra") or []
        mp = {}
        for i, m_ in enumerate(rm):
            if m_ not in mp: mp[m_] = (ry[i] if i < len(ry) else None, ra[i] if i < len(ra) else None)
        ks = sorted(mp); out = []
        for k in ks:
            if out and mp[k][1] is not None and mp[k] == mp[out[-1]]: n += 1; continue
            out.append(k)
        if out != rm:
            e["rm"], e["ry"], e["ra"] = out, [mp[k][0] for k in out], [mp[k][1] for k in out]
    if n: print(f"  月營收清理:刪除 {n} 筆標錯月份的重複資料")

def append_rev(chips, rev_bulk):
    """月營收:每月附加一筆(同月覆蓋),保留 REV_MONTHS 個月。"""
    for sid, v in rev_bulk.items():
        yoy, ym = v[0], v[1]
        amt = v[2] if len(v) > 2 else None
        if not ym: continue
        e = chips.setdefault(sid, {})
        rm, ry, ra = e.setdefault("rm", []), e.setdefault("ry", []), e.setdefault("ra", [])
        while len(ra) < len(rm): ra.append(None)
        mp = {m_: (y_, a_) for m_, y_, a_ in zip(rm, ry, ra)}          # r1061:依月份合併(同月覆蓋)、排序,不會重複
        mp[ym] = (yoy, amt)
        ks = sorted(mp)[-REV_MONTHS:]
        e["rm"], e["ry"], e["ra"] = ks, [mp[k][0] for k in ks], [mp[k][1] for k in ks]


_FM_REV_CACHE = {}
DIAG = []          # 回補診斷:每一次來源嘗試(狀態碼/筆數/訊息)都記錄,收尾寫入 c/diag.json
                   # → 之後不必翻 Actions log,直接抓 raw.githubusercontent.com/.../c/diag.json 就能驗屍

def _diag(src, target, status, rows, msg=""):
    DIAG.append({"src": src, "t": str(target)[:100], "st": status,
                 "n": rows, "m": str(msg)[:140]})

def save_diag():
    try:
        os.makedirs(C_DIR, exist_ok=True)
        with open(os.path.join(C_DIR, "diag.json"), "w", encoding="utf-8") as f:
            json.dump({"ts": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(),
                       "log": DIAG[-400:]}, f, ensure_ascii=False)
        print(f"  診斷檔:c/diag.json 寫入 {len(DIAG)} 筆嘗試記錄")
    except Exception as e:
        print(f"  [warn] 診斷檔寫入失敗: {e}")

def _fm_raw(params, tag):
    """FinMind 原始呼叫:回 rows 或 None,並把狀態碼與 msg 記進診斷檔。"""
    tok = os.environ.get("FINMIND_TOKEN", "")
    if tok: params["token"] = tok
    try:
        r = requests.get("https://api.finmindtrade.com/api/v4/data",
                         params=params, headers=UA, timeout=120)
        try:
            j = r.json()
        except Exception:
            _diag("finmind", tag, r.status_code, 0, r.text[:140]); return None
        rows = (j.get("data") if isinstance(j, dict) else None) or []
        _diag("finmind", tag, r.status_code, len(rows),
              (j.get("msg", "") if isinstance(j, dict) else ""))
        return rows
    except Exception as e:
        _diag("finmind", tag, -1, 0, e)
        return None

def _fm_get(params):
    tok = os.environ.get("FINMIND_TOKEN", "")
    if tok: params["token"] = tok
    return get_json("https://api.finmindtrade.com/api/v4/data", params=params, timeout=90)

def fm_rev_year(y):
    """FinMind 月營收「整年段」查詢:一年一次呼叫,直接用回傳列的 revenue_year /
       revenue_month 欄位歸月——不再假設 date 欄位與營收月份的對應(FinMind 的 date
       是「公告日」,比營收月份晚一個月,逐月窗口查詢會整批對錯月,這正是上一版
       可能拿 0 或錯月的原因之一)。"""
    key = f"Y{y}"
    if key in _FM_REV_CACHE: return _FM_REV_CACHE[key]
    out = {}
    rows = _fm_raw({"dataset": "TaiwanStockMonthRevenue",
                    "start_date": f"{y}-01-01", "end_date": f"{y + 1}-01-31"},
                   f"rev年段 {y}")
    for r in rows or []:
        sid = str(r.get("stock_id", "")).strip()
        rv = numf(r.get("revenue"))
        ry_, rm_ = r.get("revenue_year"), r.get("revenue_month")
        if not (sid and rv): continue
        try:
            ry_, rm_ = int(ry_), int(rm_)
        except Exception:
            try:                                   # 舊格式備援:date=公告月,營收月=前一月
                d0 = str(r.get("date", ""))[:7]
                yy0, mm0 = int(d0[:4]), int(d0[5:7]) - 1
                if mm0 == 0: yy0, mm0 = yy0 - 1, 12
                ry_, rm_ = yy0, mm0
            except Exception:
                continue
        if ry_ == y:
            out.setdefault(f"{ry_}-{rm_:02d}", {})[sid] = rv
    _FM_REV_CACHE[key] = out
    time.sleep(1.2)
    return out

_MOPS_REV_DEAD = 0   # 連續整月失敗計數:三個月所有路徑都掛 → 本輪放棄 MOPS,避免空等 40 分鐘

def _mops_rev_month(y, m):
    """MOPS 單月全市場營收表(上市/上櫃 × 本國/KY 四頁)。
       GitHub 機房直連常被擋 → 逐路輪試:直連(短逾時速敗)→ 自家 Worker(proxy.json)
       → 公共代理;每一路的結果都進診斷檔。"""
    global _MOPS_REV_DEAD
    if _MOPS_REV_DEAD >= 3: return {}
    import urllib.parse as _up
    routes = [("direct", lambda u: u)]
    try:
        if os.path.exists("proxy.json"):
            _pu = json.load(open("proxy.json", encoding="utf-8")).get("url", "").strip().rstrip("/")
            if _pu.startswith("https://"):
                routes.append(("worker", lambda u, _p=_pu: _p + "/?url=" + _up.quote(u, safe="")))
    except Exception:
        pass
    routes += [("corsproxy", lambda u: "https://corsproxy.io/?url=" + _up.quote(u, safe="")),
               ("codetabs",  lambda u: "https://api.codetabs.com/v1/proxy?quest=" + _up.quote(u, safe="")),
               ("wayback",   lambda u: "https://web.archive.org/web/2026id_/" + u)]   # id_=原始位元組(big5 不被轉碼)
    roc, out = y - 1911, {}
    # 診斷檔證實:mops.twse.com.tw/nas 回 404(非封鎖)——MOPS 2025 改版後舊版遷至 mopsov,
    # 歷史靜態頁跟著搬;mopsov 優先、mops 保留備援。
    hosts = ("https://mopsov.twse.com.tw", "https://mops.twse.com.tw")
    for mk in ("sii", "otc"):
        for sfx in ("0", "1"):
          for host in hosts:
              u = f"{host}/nas/t21/{mk}/t21sc03_{roc}_{m}_{sfx}.html"
              got0 = len(out)
              for rname, mk_r in routes:
                  try:
                      r = requests.get(mk_r(u), headers={**UA, "Referer": "https://mops.twse.com.tw/"},
                                       timeout=(12 if rname == "direct" else 40))
                      if r.status_code != 200 or len(r.content) < 2000:
                          _diag("mops月營收/" + rname, u, r.status_code, 0, f"len={len(r.content)}")
                          continue
                      html = r.content.decode("big5", errors="ignore")
                      n0 = len(out)
                      for df in pd.read_html(StringIO(html)):
                          cols = ["".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in df.columns]
                          def ci(*pats):
                              return next((i for i, c in enumerate(cols) if all(p in c for p in pats)), None)
                          i_id, i_yoy, i_amt = ci("公司", "代號"), ci("去年同月", "增減"), ci("當月營收")
                          if None in (i_id, i_yoy): continue
                          for _, row in df.iterrows():
                              sid = str(row.iloc[i_id]).strip()
                              if not (sid.isdigit() and 4 <= len(sid) <= 6): continue
                              yoy = numf(row.iloc[i_yoy])
                              if yoy is None: continue
                              out[sid] = (yoy, f"{y}-{m:02d}",
                                          numf(row.iloc[i_amt]) if i_amt is not None else None)
                      _diag("mops月營收/" + rname, u, r.status_code, len(out) - n0)
                      if len(out) > n0: break            # 這一頁拿到了,換下一頁
                  except Exception as e:
                      _diag("mops月營收/" + rname, u, -1, 0, e)
              time.sleep(0.3)
              if len(out) > got0: break        # 此頁已從這個主機取得,不再打第二主機
    if not out: _MOPS_REV_DEAD += 1
    else: _MOPS_REV_DEAD = 0
    return out

def backfill_rev_months(chips, months=25):
    """月營收逐月回補:FinMind 年段查詢(1 年 1 次呼叫)為主、MOPS 代理鏈為輔;
       全部嘗試進 c/diag.json。補齊後自動略過。"""
    cnt = {}
    for e in chips.values():
        for ym in e.get("rm") or []:
            cnt[ym] = cnt.get(ym, 0) + 1
    n_all = max(sum(1 for e in chips.values() if e.get("rm")), 1)
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    y, m = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)
    todo = []
    for _ in range(months):
        if cnt.get(f"{y}-{m:02d}", 0) < n_all * 0.3:
            todo.append((y, m))
        m -= 1
        if m == 0: y, m = y - 1, 12
    if not todo:
        print("  月營收回補:歷史已完整,略過"); return
    years = sorted({yy for (yy, _) in todo} | {yy - 1 for (yy, _) in todo})
    fm = {}
    for yy in years:
        fm.update(fm_rev_year(yy))
        if not _FM_REV_CACHE.get(f"Y{yy}"):     # 診斷已證實免費層擋全市場查詢(400 Sponsor)——首年就空則整批跳過
            print("  [info] FinMind 全市場營收查詢遭方案層級拒絕(Sponsor 限定),改走 MOPS 靜態頁")
            break
    got_fm = got_mops = 0
    for (yy, mm) in todo:
        ym = f"{yy}-{mm:02d}"
        one = {}
        cur, prv = fm.get(ym) or {}, fm.get(f"{yy - 1}-{mm:02d}") or {}
        if cur and prv:
            for sid, rv in cur.items():
                p = prv.get(sid)
                if p: one[sid] = (round((rv / p - 1) * 100, 2), ym, rv / 1000.0)
            if len(one) >= 300: got_fm += 1
        if len(one) < 300:
            mo = _mops_rev_month(yy, mm)
            if mo:
                got_mops += 1
                for sid, v in mo.items(): one.setdefault(sid, v)
        if not one: continue
        for sid, (yoy, ym2, amt) in one.items():
            e = chips.setdefault(sid, {})
            rm, ry, ra = e.setdefault("rm", []), e.setdefault("ry", []), e.setdefault("ra", [])
            while len(ra) < len(rm): ra.append(None)
            mp = {rm[i]: (ry[i], ra[i]) for i in range(len(rm))}
            mp[ym2] = (yoy, amt)
            ks = sorted(mp)[-REV_MONTHS:]
            e["rm"] = ks
            e["ry"] = [mp[k][0] for k in ks]
            e["ra"] = [mp[k][1] for k in ks]
    depths = sorted(len(e.get("rm") or []) for e in chips.values() if e.get("rm"))
    print(f"  月營收回補:目標 {len(todo)} 個月、FinMind 成功 {got_fm}、MOPS 成功 {got_mops},"
          f"回補後月數中位數 {depths[len(depths)//2] if depths else 0}")

def latest_due_quarter(today=None):
    """依法定申報期限推算「現在應該已公布」的最新季別(一般業):
       Q1→5/15、Q2→8/14、Q3→11/14、年報(Q4)→隔年 3/31。抓寬限幾天避免搶跑。"""
    d = today or TODAY
    y, md = d.year, (d.month, d.day)
    if md >= (11, 16): return f"{y}Q3"
    if md >= (8, 16):  return f"{y}Q2"
    if md >= (5, 17):  return f"{y}Q1"
    if md >= (4, 2):   return f"{y - 1}Q4"
    return f"{y - 1}Q3"

def fm_stock_rev(sid):
    """FinMind「個股」月營收(data_id 查詢,免費層可用——被 Sponsor 擋的只有全市場批次)。
       回 [(ym, yoy, 千元)] 由舊到新;失敗回 []。"""
    try:
        start = (dt.date.today() - dt.timedelta(days=40 * 30)).isoformat()
        rows = _fm_raw({"dataset": "TaiwanStockMonthRevenue",
                        "data_id": sid, "start_date": start}, f"個股營收 {sid}") or []
        by = {}
        for r in rows:
            try:
                by[f"{int(r['revenue_year'])}-{int(r['revenue_month']):02d}"] = float(r["revenue"])
            except Exception:
                continue
        out = []
        for ym in sorted(by)[-36:]:
            py = f"{int(ym[:4]) - 1}{ym[4:]}"
            yoy = round((by[ym] / by[py] - 1) * 100, 2) if by.get(py) else None
            out.append((ym, yoy, round(by[ym] / 1000)))
        return [x for x in out if x[1] is not None]
    except Exception:
        return []

def fm_stock_margins(sid):
    """FinMind「個股」綜合損益表(data_id 查詢)→ [(季, 毛利率, 營益率, 純益率, 營收百萬)]。"""
    try:
        start = (dt.date.today() - dt.timedelta(days=800)).isoformat()
        rows = _fm_raw({"dataset": "TaiwanStockFinancialStatements",
                        "data_id": sid, "start_date": start}, f"個股財報 {sid}") or []
        agg = {}
        for r in rows:
            d0, t0 = str(r.get("date", ""))[:10], str(r.get("type", ""))
            v0 = numf(r.get("value"))
            if len(d0) == 10 and t0 and v0 is not None:
                q = f"{d0[:4]}Q{(int(d0[5:7]) + 2) // 3}"
                agg.setdefault(q, {})[t0] = v0
        def pick(m, *cands):
            for c in cands:
                if c in m: return m[c]
            return None
        out = []
        for q in sorted(agg):
            m = agg[q]
            rv = pick(m, "Revenue", "OperatingRevenue")
            gp, oi = pick(m, "GrossProfit"), pick(m, "OperatingIncome")
            ni = pick(m, "IncomeAfterTaxes", "IncomeAfterTax", "NetIncome")
            if not rv or rv <= 0 or None in (gp, oi, ni): continue
            out.append((q, round(gp / rv * 100, 2), round(oi / rv * 100, 2),
                        round(ni / rv * 100, 2), round(rv / 1e6, 1)))
        return out[-10:]
    except Exception:
        return []

def save_fin_source(sid, payload, kind="fin_raw"):
    """r1158: immutable provider/legacy financial snapshots; already included by archive/hist commit."""
    import gzip, hashlib
    from pathlib import Path
    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(sid)):
        raise ValueError("Invalid security id")
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    path = Path("archive/hist") / kind / str(sid) / (hashlib.sha256(raw).hexdigest() + ".json.gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists(): path.write_bytes(gzip.compress(raw, mtime=0))
    return str(path).replace("\\", "/")


def fm_stock_ocf(sid):
    """FinMind 個股現金流量表 → 近四季「營業活動現金流」合計(元);失敗回 None。"""
    try:
        start = (dt.date.today() - dt.timedelta(days=1000)).isoformat()
        rows = _fm_raw({"dataset": "TaiwanStockCashFlowsStatement",
                        "data_id": sid, "start_date": start}, f"個股現金流 {sid}") or []
        byq = {}
        for r in rows:
            t0 = str(r.get("type", ""))
            if "CashFlowsFromOperatingActivities" not in t0 and "營業活動" not in t0: continue
            d0 = str(r.get("date", ""))[:10]
            v0 = numf(r.get("value"))
            if len(d0) == 10 and v0 is not None:
                byq[d0] = v0                                # 現金流量表為累計數:取各季底累計
        if not byq: return None
        # r1158: only four adjacent, reconstructible quarters qualify.
        return cashflow_ttm(byq)[0]
    except Exception:
        return None

_FIN_TYPES_LOGGED = {"n": 0}
def fm_stock_fin(sid):
    """r1136:FinMind 個股「現金流量表 + 資產負債表」→ 財務體質(億元):
       近四季營業現金流 ocf4、資本支出 capex4、自由現金流 fcf4;最新季 現金 cash、借款 debt、淨值 eq、總資產 ta、
       流動比 cur(%)、負債比 dr(%)、存貨 inv、應收 ar、季別 q。失敗回 None。"""
    try:
        start = (dt.date.today() - dt.timedelta(days=1000)).isoformat()
        cf = _fm_raw({"dataset": "TaiwanStockCashFlowsStatement", "data_id": sid, "start_date": start}, f"個股現金流 {sid}") or []
        time.sleep(0.35)
        bs = _fm_raw({"dataset": "TaiwanStockBalanceSheet", "data_id": sid, "start_date": start}, f"個股資產負債 {sid}") or []
        out = {}
        # 現金流(累計數 → 還原單季 → 近四季合計)
        def singles(key_pat):
            byq = {}
            for r in cf:
                t0 = str(r.get("type", ""))
                if not re.search(key_pat, t0): continue
                d0 = str(r.get("date", ""))[:10]; v0 = numf(r.get("value"))
                if len(d0) == 10 and v0 is not None: byq[d0] = v0
            return cashflow_ttm(byq)
        if _FIN_TYPES_LOGGED["n"] < 1 and cf:
            print(f"  [diag] 現金流量表欄位({sid}):{sorted(set(str(r.get('type','')) for r in cf))[:45]}")
        ocf4, cf_quality = singles(r"^CashFlowsFromOperatingActivities$|營業活動")
        capex4, capex_quality = singles(r"^PropertyAndPlantAndEquipment$|AcquisitionOfPropertyPlantAndEquipment|PropertyPlantAndEquipment.*(Acqui|Purchase)|取得不動產|購置不動產")   # r1148:FinMind 現金流量表的資本支出欄叫 PropertyAndPlantAndEquipment(負值)
        # r1158: preserve source components and actual fetch time, not an invented announcement time.
        raw_ref = save_fin_source(sid, {"cf": cf, "bs": bs}) if cf or bs else None
        out.update(cf_quality=cf_quality, capex_quality=capex_quality,
                   source_raw=raw_ref, fetched_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                   source="FinMind", published_at=None)
        if ocf4 is not None:
            out["ocf4"] = round(ocf4 / 1e8, 2)
            if capex4 is not None and capex_quality["periods"] == cf_quality["periods"]:
                out["capex4"] = round(abs(capex4) / 1e8, 2)
                out["fcf4"] = round((ocf4 - abs(capex4)) / 1e8, 2)
        # 資產負債表(最新季)
        if bs:
            dmax = max(str(r.get("date", ""))[:10] for r in bs)
            m = {str(r.get("type", "")): numf(r.get("value")) for r in bs if str(r.get("date", ""))[:10] == dmax}
            if _FIN_TYPES_LOGGED["n"] < 1:
                _FIN_TYPES_LOGGED["n"] += 1
                print(f"  [diag] 資產負債表欄位({sid}):{[k for k in m if not k.endswith('_per')][:40]}")
            def pick(*cands):
                for c in cands:
                    if c in m and m[c] is not None: return m[c]
                return None
            cash = pick("CashAndCashEquivalents"); ta = pick("TotalAssets"); tl = pick("Liabilities", "TotalLiabilities")
            eq = pick("Equity", "TotalEquity", "EquityAttributableToOwnersOfParent")
            ca = pick("CurrentAssets"); cl = pick("CurrentLiabilities")
            inv = pick("Inventories"); ar = pick("AccountsReceivableNet")
            sb = pick("ShorttermBorrowings") or 0; lb = pick("LongtermBorrowings", "LongtermBorrowingsNoncurrent") or 0
            cur_lb = pick("CurrentPortionOfLongtermBorrowings", "LongtermBorrowingsCurrentPortion") or 0
            bond = pick("BondsPayable", "BondsPayableNoncurrent") or 0
            q = f"{dmax[:4]}Q{(int(dmax[5:7]) + 2) // 3}"
            out["q"] = q
            for k, v in (("cash", cash), ("ta", ta), ("eq", eq), ("inv", inv), ("ar", ar)):
                if v is not None: out[k] = round(v / 1e8, 2)
            out["debt"] = round((sb + lb + cur_lb + bond) / 1e8, 2)
            if ta and tl is not None: out["dr"] = round(tl / ta * 100, 1)
            if ca and cl: out["cur"] = round(ca / cl * 100, 1)
        return out if cf or bs else None
    except Exception as e:
        print(f"  [warn] 財務體質 {sid}: {str(e)[:60]}")
        return None

def backfill_perstock(chips, comps, rev_n=250, q_n=120, cf_n=100):
    """全市場逐檔磨補(FinMind 個股查詢,免費層實證可用——深度層圖表在瀏覽器端
       走同一條路早就畫得出 36 個月)。每輪補 rev_n 檔營收 + q_n 檔季報,
       依代號排序推進,一天多輪排程約 2~3 天磨完全市場;補齊後自動歸零成本。"""
    tw = sorted(c["id"] for c in comps if c.get("market") == "TW" and not c.get("etf"))
    need_r = [sid for sid in tw if len((chips.get(sid) or {}).get("rm") or []) < 13][:rev_n]
    ldq = latest_due_quarter()
    def _fq(sid): return (chips.get(sid) or {}).get("fq") or []
    need_q_all = [sid for sid in tw if (ldq not in _fq(sid)) or len(_fq(sid)) < 6]
    need_q_all.sort(key=lambda sid: (ldq in _fq(sid), sid))     # 缺「最新季」者最優先(這就是滿版「2026Q2 無資料」的來源)
    q_budget = q_n + max(0, rev_n - len(need_r))                # 營收磨完後額度全數讓給季報
    need_q = need_q_all[:q_budget]
    n_have_ldq = sum(1 for sid in tw if ldq in _fq(sid))
    print(f"  當季({ldq})季報已入庫 {n_have_ldq}/{len(tw)} 檔,本輪補 {len(need_q)} 檔(含缺最新季 {sum(1 for x in need_q if ldq not in _fq(x))} 檔)")
    if not need_r and not need_q and cf_n <= 0:
        print("  個股磨補:營收/季報深度已達標,略過"); return
    okr = okq = 0
    for sid in need_r:
        rows = fm_stock_rev(sid)
        time.sleep(0.35)
        if not rows: continue
        e = chips.setdefault(sid, {})
        rm, ry, ra = e.setdefault("rm", []), e.setdefault("ry", []), e.setdefault("ra", [])
        while len(ra) < len(rm): ra.append(None)
        mp = {rm[i]: (ry[i], ra[i]) for i in range(len(rm))}
        for (ym, yoy, amt) in rows:
            mp.setdefault(ym, (yoy, amt))                  # 官方已寫入的月份不覆蓋
        ks = sorted(mp)[-REV_MONTHS:]
        e["rm"], e["ry"], e["ra"] = ks, [mp[k][0] for k in ks], [mp[k][1] for k in ks]
        okr += 1
    for sid in need_q:
        rows = fm_stock_margins(sid)
        time.sleep(0.35)
        if not rows: continue
        for (q, gm, om, nm, rv) in rows:
            e = chips.setdefault(sid, {})
            if q in (e.get("fq") or []): continue          # 官方季不覆蓋
            _put_margin(e, q, gm, om, nm, rv)
        okq += 1
    ldq2 = latest_due_quarter()
    # r1158: migrate legacy values before clearing unsafe derived fields; old numbers remain immutable.
    for sid in tw:
        e = chips.get(sid) or {}
        fin = e.get("fin") or {}
        if fin and not (fin.get("cf_quality") or {}).get("version"):
            ref = save_fin_source(sid, {"legacy_fin": fin, "ocfr": e.get("ocfr"), "ocfq": e.get("ocfq")}, "fin_legacy")
            e["fin"] = dict(fin, ocf4=None, capex4=None, fcf4=None, legacy_source=ref,
                cf_quality={"version": 1, "complete": False, "missing_reason": "legacy_unverified"})
            e["ocfr"] = None
            e["ocfr_quality"] = {"complete": False}
    need_c = [sid for sid in tw if financial_retry_due(chips.get(sid) or {}, ldq2, dt.date.today())
              and len((chips.get(sid) or {}).get("fq") or []) >= 3]
    need_c.sort(key=lambda sid: (((chips.get(sid) or {}).get("fin_fetch") or {}).get("attempt_date", ""), sid))
    need_c = need_c[:cf_n]
    okc = 0
    okf = 0
    for sid in need_c:                                     # ⑩ 盈餘品質:近四季 OCF ÷ 近四季淨利(qr×nm 回推)+ r1136 財務體質(現金/借款/流動比/負債比/自由現金流)
        fin = fm_stock_fin(sid)
        time.sleep(0.35)
        e = chips.setdefault(sid, {})
        stamp = dt.date.today().isoformat()
        e["fin_fetch"] = {"version": 1, "attempt_date": stamp, "status": "failed"}
        if not fin: continue
        if e.get("fin"):
            fin["previous_source"] = save_fin_source(sid, {"fin": e["fin"], "ocfr": e.get("ocfr")}, "fin_versions")
        previous = e.get("fin") or {}
        for key in ("q", "cash", "ta", "eq", "inv", "ar", "debt", "dr", "cur"):
            if key not in fin and key in previous: fin[key] = previous[key]
        e["fin"] = fin
        e["ocfr"] = None
        e["ocfr_quality"] = {"complete": False}
        quality = fin.get("cf_quality") or {}
        e["fin_fetch"]["status"] = "complete" if quality.get("complete") and fin.get("q") else "incomplete"
        if quality.get("complete") and fin.get("q"):
            e["ocfq"] = min(fin["q"], (quality.get("periods") or [fin["q"]])[-1])
            e["fin_fetch"]["success_date"] = stamp
        if fin.get("q"): okf += 1
        ocf = fin.get("ocf4")
        ni = aligned_income(e.get("fq") or [], e.get("qr") or [], e.get("nm") or [], quality.get("periods") or [])
        if ocf is not None and ni is not None and ni > 1e6:
            e["ocfr"] = round(ocf * 1e8 / ni, 2)
            e["ocfr_quality"] = {"complete": True, "periods": quality["periods"], "income_basis": "revenue_times_net_margin_estimate"}
            okc += 1
    print(f"  盈餘品質(OCF/淨利):更新 {okc}/{len(need_c)} 檔;財務體質:{okf} 檔(全市場已有 {sum(1 for v in chips.values() if isinstance(v, dict) and v.get('fin'))} 檔)")
    print(f"  個股磨補(FinMind data_id):營收 {okr}/{len(need_r)} 檔、季報 {okq}/{len(need_q)} 檔"
          f"(待補存量:營收 {sum(1 for sid in tw if len((chips.get(sid) or {}).get('rm') or [])<13)} 檔)")

def latest_rev(sid, rev_bulk, chips):
    """回傳該股「最新月份」的 (YoY, 年月, 金額):比較本次官方彙總與站內逐月歷史,
    一律取月份較新者。避免某次來源抓失敗時,基本面卡片倒退回舊月份、與營收趨勢圖不同步。"""
    rv = rev_bulk.get(sid)                       # (yoy, ym, amt) 或 None
    e = (chips or {}).get(sid) or {}
    rm, ry = e.get("rm") or [], e.get("ry") or []
    if rm and ry and ry[-1] is not None:
        if (not rv) or (str(rm[-1]) > str(rv[1] or "")):
            ra = e.get("ra") or []
            rv = (ry[-1], rm[-1], ra[-1] if ra else None)
    return rv

def build_inst(chips):
    """從籌碼歷史彙算 5/20/60 日合計與外資連買天數,供評分與前端摘要。"""
    inst = {}
    for sid, e in chips.items():
        f, t, g = e.get("f") or [], e.get("t") or [], e.get("g") or []
        if not f: continue
        st = 0
        for v in reversed(f):
            if v > 0: st += 1
            else: break
        inst[sid] = {"f5": sum(f[-5:]), "t5": sum(t[-5:]),
                     "f20": sum(f[-20:]), "t20": sum(t[-20:]),
                     "f60": sum(f[-60:]), "t60": sum(t[-60:]),
                     "g5": sum(g[-5:]), "fst": st, "nd": len(f)}
    return inst

# ═══════════════ 台股價格:Yahoo 批次(GitHub 機房可達)═══════════════
def _yahoo_batch(tickers, hist, idmap):
    """已全面停用:本系統不再向 Yahoo 取得任何資料。"""
    if tickers:
        print(f"  [note] Yahoo 已停用,略過 {len(tickers)} 檔(改由官方源供應)")
    return set()

def update_tw_prices(hist, tw_comps):
    """v3 純官方:證交所/櫃買全市場單日檔續寫+開檔(fill_tw_daily_official);
    上市缺歷史者用證交所 STOCK_DAY(月檔)回補近七個月,每輪限量 60 檔;
    上櫃缺歷史者由官方單日檔逐日長大。全程零 Yahoo。"""
    try:
        fill_tw_daily_official(hist, tw_comps)
    except Exception as e:
        print(f"  [warn] 官方日行情: {e}")
    try:
        backfill_twse_bulk(hist, tw_comps)      # 上市:MI_INDEX 全市場單日檔
    except Exception as e:
        print(f"  [warn] 上市批次回補: {e}")
    try:
        backfill_tpex_bulk(hist, tw_comps)      # 上櫃:櫃買日收盤行情單日檔
    except Exception as e:
        print(f"  [warn] 上櫃批次回補: {e}")
    stale = [c for c in tw_comps
             if c.get("ex") == "tse"
             and len((hist.get(c["id"]) or {}).get("d") or []) < 40][:20]
    if stale:
        fixed = 0
        for c in stale:
            try:
                if backfill_twse_history(hist, c["id"]):
                    fixed += 1
            except Exception:
                pass
            time.sleep(0.4)
        print(f"  漏網補強(逐檔 STOCK_DAY):{fixed}/{len(stale)} 檔")
    try:
        topup_recent_days(hist, tw_comps)       # r704:每班自我補洞(近 10 日誰缺補誰)
    except Exception as e:
        print(f"  [warn] 補洞: {e}")
    print(f"  台股價格:官方源續寫完成(零 Yahoo)")

def topup_recent_days(hist, tw_comps, back=10):
    """r704 每班自我補洞:近 back 個日曆日內,哪個交易日的 K「多數股票都缺」,
    就用 MI_INDEX(上市)/櫃買單日檔(上櫃)整天抓回來,**用合併排序插入**(能補中間缺口,
    不像 append_bar 只能往後接)。解決:openapi 收盤檔常給前一日舊資料 → 當天那根被跳過、
    排程被 GitHub 丟班 → 缺的日子變永久黑洞、K 線永遠慢一拍的問題。"""
    now_tp = dt.datetime.utcnow() + dt.timedelta(hours=8)
    ids = {"tse": [c["id"] for c in tw_comps if c.get("ex") == "tse"],
           "otc": [c["id"] for c in tw_comps if c.get("ex") == "otc"]}
    fetchers = {"tse": lambda d: _mi_index_day(d.strftime("%Y%m%d")), "otc": _tpex_quote_day}
    holes = 0
    for ex in ("tse", "otc"):
        pool = ids[ex]
        if not pool: continue
        sample = pool if len(pool) <= 400 else pool[::max(1, len(pool)//400)]   # 覆蓋率抽樣即可,省記憶體時間
        for k in range(back):
            d = now_tp.date() - dt.timedelta(days=k)
            if d.weekday() >= 5: continue
            if d == now_tp.date() and now_tp.hour * 60 + now_tp.minute < 14 * 60 + 10:
                continue                                    # 當天 14:10 前官方單日檔還沒生,不白打
            iso = d.isoformat()
            got = sum(1 for sid in sample if iso in ((hist.get(sid) or {}).get("d") or []))
            if got >= len(sample) * 0.85:
                continue                                    # 這天大多數股票已有 → 不是洞
            rows = fetchers[ex](d)
            time.sleep(0.4)
            if not rows:
                print(f"  補洞({ex} {iso}):官方尚無資料(可能休市/未產檔)")
                continue
            fixed = 0
            for sid in pool:
                r = rows.get(sid)
                if not r: continue
                e = hist.get(sid) or {"d": [], "o": []}
                if iso in (e.get("d") or []): continue
                merged = dict(zip(e.get("d") or [], e.get("o") or []))
                merged[iso] = list(r)
                ks = sorted(merged)[-KEEP_BARS:]
                hist[sid] = {"d": ks, "o": [merged[kk] for kk in ks]}
                fixed += 1
            holes += 1
            print(f"  補洞({ex} {iso}):插入 {fixed} 檔")
    if not holes:
        print("  補洞:近 %d 日 K 線完整,免補" % back)


def _mi_index_day(dstr):
    """證交所 MI_INDEX 全市場單日收盤行情(type=ALLBUT0999,含 ETF):
       一次呼叫拿到「當天所有上市股」的 OHLCV → {代號:(開,高,低,收,張)};休市/失敗回 {}。"""
    try:
        j = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
                     f"?date={dstr}&type=ALLBUT0999&response=json", timeout=45)
    except Exception:
        return {}
    if not isinstance(j, dict):
        return {}
    tabs = []
    if isinstance(j.get("tables"), list):
        for t in j["tables"]:
            if isinstance(t, dict) and t.get("fields") and t.get("data"):
                tabs.append((t["fields"], t["data"]))
    for i in range(1, 10):                       # 舊版格式 fields1/data1 … 一併相容
        f0, d0 = j.get(f"fields{i}"), j.get(f"data{i}")
        if f0 and d0: tabs.append((f0, d0))
    out = {}
    for fields, data in tabs:
        i_id = _pick(fields, "證券代號")
        i_c  = _pick(fields, "收盤價")
        if i_id is None or i_c is None: continue
        i_o, i_h, i_l = _pick(fields, "開盤價"), _pick(fields, "最高價"), _pick(fields, "最低價")
        i_v = _pick(fields, "成交股數")
        for row in data:
            try:
                sid = str(row[i_id]).strip().upper()
                c2 = numf(row[i_c])
                if not sid or not c2 or c2 <= 0: continue
                o2 = (numf(row[i_o]) if i_o is not None else None) or c2
                h2 = (numf(row[i_h]) if i_h is not None else None) or max(o2, c2)
                l2 = (numf(row[i_l]) if i_l is not None else None) or min(o2, c2)
                v2 = (numf(row[i_v]) if i_v is not None else None) or 0
                out[sid] = (round(o2, 2), round(h2, 2), round(l2, 2), round(c2, 2), int(v2 // 1000))
            except Exception:
                continue
        if out: break
    return out

def _tpex_quote_day(d):
    """櫃買:單日全上櫃收盤行情 → {代號:(開,高,低,收,張)};非交易日/失敗回 {}。
       新站 afterTrading/otc 走不通時自動退回舊站 stk_quote_result.php。"""
    out = {}
    try:
        j = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/otc",
                     {"date": d.strftime("%Y/%m/%d"), "type": "EW", "response": "json"},
                     timeout=45, tries=2)
        for tb in (j.get("tables") or []):
            flds = tb.get("fields") or []
            i_id, i_c = _pick(flds, "代號"), _pick(flds, "收盤")
            if i_id is None or i_c is None: continue
            i_o, i_h, i_l = _pick(flds, "開盤"), _pick(flds, "最高"), _pick(flds, "最低")
            i_v = _pick(flds, "成交股數")
            for r in tb.get("data") or []:
                try:
                    sid = str(r[i_id]).strip().upper()
                    c2 = numf(r[i_c])
                    if not sid or not c2 or c2 <= 0: continue
                    o2 = (numf(r[i_o]) if i_o is not None else None) or c2
                    h2 = (numf(r[i_h]) if i_h is not None else None) or max(o2, c2)
                    l2 = (numf(r[i_l]) if i_l is not None else None) or min(o2, c2)
                    v2 = (numf(r[i_v]) if i_v is not None else None) or 0
                    out[sid] = (round(o2, 2), round(h2, 2), round(l2, 2), round(c2, 2), int(v2 // 1000))
                except Exception:
                    continue
            if out: break
    except Exception:
        pass
    if out: return out
    try:                                          # 舊站備援:aaData 固定欄位
        j2 = get_json("https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php",
                      {"l": "zh-tw", "d": f"{d.year-1911}/{d.month:02d}/{d.day:02d}", "o": "json"},
                      timeout=45, tries=2)
        for r in (j2.get("aaData") or []):
            try:
                sid = str(r[0]).strip().upper()
                c2, o2, h2, l2 = numf(r[2]), numf(r[4]), numf(r[5]), numf(r[6])
                v2 = numf(r[7]) or 0
                if not sid or not c2 or c2 <= 0: continue
                o2 = o2 or c2; h2 = h2 or max(o2, c2); l2 = l2 or min(o2, c2)
                out[sid] = (round(o2, 2), round(h2, 2), round(l2, 2), round(c2, 2), int(v2 // 1000))
            except Exception:
                continue
    except Exception:
        pass
    # r1128:休市日(颱風假)櫃買仍回「全部股票 開=高=低=收、量 0」的假行情 → 986 檔多了一根 2026-07-10 的假 K;整批超過九成零量就當沒開市
    if out:
        z = sum(1 for v in out.values() if v[4] == 0 and v[0] == v[1] == v[2] == v[3])
        if z >= 0.9 * len(out):
            print(f"  櫃買 {d}:{z}/{len(out)} 檔零量平盤 → 當休市,不寫"); return {}
    return out

def _bulk_backfill(hist, tw_comps, ex, fetcher, label, max_days, need_bars=240):
    """K 線史批次回補共用引擎:一天一次呼叫補「當天全部個股」。
       舊法逐檔 STOCK_DAY(1 檔 13 次呼叫、每輪限 60 檔)765 檔要 13 個交易日才補得完;
       這裡一輪就把整個市場補到一年深度,且自動跳過「多數股票都已經有」的日期,
       補滿之後下一輪 need 為空即整段略過,不浪費呼叫。"""
    need = {c["id"] for c in tw_comps if c.get("ex") == ex
            and len((hist.get(c["id"]) or {}).get("d") or []) < need_bars}
    # r917:這個掃描要抓 270 天的全市場行情(每天 1~3 秒,被證交所限流時更久),之前「每一輪」都跑,
    #      新上市股永遠補不滿 → 每輪白掃 3 小時,把 AI Pick 換股、推播全部拖晚。
    #      改成:只在 17:00 後或休市日跑、一天最多一次;短的檔數沒增加就不重跑。
    try:
        _st = json.load(open("k/_bulk_state.json", encoding="utf-8"))
    except Exception:
        _st = {}
    _now = dt.datetime.utcnow() + dt.timedelta(hours=8)
    _rec = _st.get(ex) or {}
    _can = (_now.hour >= 17 or _now.weekday() >= 5)
    if need and (not _can or (_rec.get("date") == TODAY.isoformat() and len(need) <= int(_rec.get("need", 0)))):
        print(f"  批次回補({label}):{len(need)} 檔 K 棒偏短(多為新上市),{'盤中不掃' if not _can else '今天已掃過'},略過"); return
    if need:
        _st[ex] = {"date": TODAY.isoformat(), "need": len(need)}
        os.makedirs("k", exist_ok=True)
        json.dump(_st, open("k/_bulk_state.json", "w", encoding="utf-8"))
    if not need:
        print(f"  批次回補({label}):K 線史已達 {need_bars} 根以上,略過"); return
    N = len(need)
    have_cnt = {}
    for sid in need:
        for dd in (hist.get(sid) or {}).get("d") or []:
            have_cnt[dd] = have_cnt.get(dd, 0) + 1
    days, d = [], TODAY
    while len(days) < max_days and (TODAY - d).days < 460:
        if d.weekday() < 5 and have_cnt.get(d.isoformat(), 0) < N * 0.9:
            days.append(d)
        d -= dt.timedelta(days=1)
    add, n_hit = {sid: {} for sid in need}, 0
    for dd in days:
        rows = fetcher(dd)
        time.sleep(0.45)
        if not rows: continue                     # 休市或當天無資料
        n_hit += 1
        iso = dd.isoformat()
        for sid in need:
            r = rows.get(sid)
            if r: add[sid][iso] = list(r)
    fixed = 0
    for sid in need:
        got = add.get(sid) or {}
        if not got: continue
        e = hist.get(sid) or {"d": [], "o": []}
        merged = dict(zip(e.get("d") or [], e.get("o") or []))
        merged.update(got)                        # 新舊合併後重排,舊資料也能往前補
        ks = sorted(merged)[-KEEP_BARS:]
        if len(ks) > len(e.get("d") or []):
            hist[sid] = {"d": ks, "o": [merged[k] for k in ks]}
            fixed += 1
    deep = sorted(len((hist.get(s) or {}).get("d") or []) for s in need)
    print(f"  批次回補({label}):掃 {len(days)} 日 / 有效 {n_hit} 日,修復 {fixed}/{N} 檔,"
          f"回補後 K 棒中位數 {deep[len(deep)//2] if deep else 0} 根")

def backfill_twse_bulk(hist, tw_comps, max_days=270):
    """上市:證交所 MI_INDEX 全市場單日檔,一輪補滿一年(約 250 個交易日)。"""
    _bulk_backfill(hist, tw_comps, "tse",
                   lambda d: _mi_index_day(d.strftime("%Y%m%d")),
                   "上市 MI_INDEX", max_days)

def backfill_tpex_bulk(hist, tw_comps, max_days=270):
    """上櫃:櫃買日收盤行情單日檔,補到與上市同樣的一年深度(原本只能逐日累積,長期只有 150 根)。"""
    _bulk_backfill(hist, tw_comps, "otc", _tpex_quote_day, "上櫃 日收盤行情", max_days)

def backfill_twse_history(hist, sid, months=13):
    """證交所 STOCK_DAY(個股月檔):回補近 N 個月日K,重建完整序列。"""
    e = {"d": [], "o": []}
    d0 = TODAY.replace(day=1)
    heads = []
    for k in range(months - 1, -1, -1):
        y = d0.year
        m = d0.month - k
        while m <= 0:
            m += 12; y -= 1
        heads.append(f"{y}{m:02d}01")
    for hd in heads:
        try:
            j = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
                         f"?date={hd}&stockNo={sid}&response=json", timeout=25)
            for row in (j or {}).get("data") or []:
                try:
                    ds = row[0].strip()          # 民國 115/07/01
                    p3 = ds.split("/")
                    iso = f"{int(p3[0])+1911}-{p3[1]}-{p3[2]}"
                    vol = int(str(row[1]).replace(",", "")) // 1000   # 股→張
                    o2 = float(str(row[3]).replace(",", ""))
                    h2 = float(str(row[4]).replace(",", ""))
                    l2 = float(str(row[5]).replace(",", ""))
                    c2 = float(str(row[6]).replace(",", ""))
                    if c2 <= 0: continue
                    e["d"].append(iso)
                    e["o"].append([round(o2,2), round(h2,2), round(l2,2), round(c2,2), vol])
                except Exception:
                    continue
        except Exception:
            pass
        time.sleep(0.35)
    if len(e["d"]) >= 15:
        e["d"] = e["d"][-KEEP_BARS:]; e["o"] = e["o"][-KEEP_BARS:]
        hist[sid] = e
        return True
    return False

OFF_CHG = {}   # 官方當日漲跌%(fill_tw_daily_official 填入,主迴圈覆蓋 chg)
OFF_CHG_D = {}  # r1110:該筆漲跌的日期——10/15 深夜 openapi 仍回 10/14 的檔,chg 被蓋成前一天的 +7.69%(金像電)而價格是 10/15 收盤 → 兩者對不上;只有日期跟 K 線最後一根相同才用

def fill_tw_daily_official(hist, comps):
    """證交所 STOCK_DAY_ALL + 櫃買 daily_close_quotes:一天各一次呼叫,
    對「K線缺最新交易日」的個股用官方 OHLCV 追加當日K棒(Yahoo 限流時的保命線)。"""
    def numf2(x):
        try:
            v = float(str(x).replace(",", "").strip())
            return v if v > 0 else None
        except Exception:
            return None
    def roc_iso(s):
        s = "".join(ch for ch in str(s) if ch.isdigit())
        if len(s) == 7:   # 民國 1150708
            return f"{int(s[:3])+1911}-{s[3:5]}-{s[5:7]}"
        if len(s) == 8:   # 西元 20260708
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        return None
    rows = {}
    def grab(url, tag):
        try:
            arr = get_json(url, timeout=50)
            if not isinstance(arr, list) or not arr: return
            keys = list(arr[0].keys())
            k = lambda *ns: next((x for x in keys if any(n.lower() in x.lower() for n in ns)), None)
            kid = k("code", "SecuritiesCompanyCode")
            ko, kh, kl, kc = k("open"), k("high"), k("low"), k("clos")
            kv2 = k("tradevolume", "tradingshares", "sharestraded", "volume")
            kd = k("date", "日期")
            kch = k("change", "漲跌")
            if not (kid and kc):
                print(f"  [warn] 官方日行情({tag})欄位不符: {keys[:6]}"); return
            n = 0
            for r in arr:
                sid = str(r.get(kid, "")).strip().upper()
                c2 = numf2(r.get(kc))
                if not sid or c2 is None: continue
                o2 = numf2(r.get(ko)) or c2
                h2 = numf2(r.get(kh)) or max(o2, c2)
                l2 = numf2(r.get(kl)) or min(o2, c2)
                v2 = numf2(r.get(kv2)) or 0
                d2 = roc_iso(r.get(kd)) if kd else None
                rows[sid] = (d2, round(o2, 2), round(h2, 2), round(l2, 2), round(c2, 2), int(v2 // 1000))
                if kch is not None:
                    try:
                        chv = float(str(r.get(kch, "")).replace(",", "").replace("+", ""))
                        base = c2 - chv
                        if base > 0:
                            OFF_CHG[sid] = round(chv / base * 100, 2)
                            OFF_CHG_D[sid] = d2                      # r1110:記下這筆漲跌是哪一天的(openapi 常回前一交易日的舊檔)
                    except Exception:
                        pass
                n += 1
            print(f"  官方日行情({tag}):{n} 檔")
        except Exception as e:
            print(f"  [warn] 官方日行情({tag}): {e}")
    grab("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", "上市")
    grab("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", "上櫃")
    # 保命線:openapi 被擋/回傳非 JSON 時,整批上市股會一天都補不到 K 棒 → 改走 MI_INDEX
    stale = False
    try:                                          # r704:openapi 常在收盤後仍回前一交易日 → 視同沒拿到,交給 MI_INDEX
        from collections import Counter as _C
        _ds = _C(d for d, *_ in rows.values() if d)
        _md = _ds.most_common(1)[0][0] if _ds else None
        _tp = dt.datetime.utcnow() + dt.timedelta(hours=8)
        _exp = _tp.date()
        while _exp.weekday() >= 5: _exp -= dt.timedelta(days=1)
        if _tp.weekday() < 5 and _tp.hour * 60 + _tp.minute < 14 * 60 + 10:
            _exp -= dt.timedelta(days=1)
            while _exp.weekday() >= 5: _exp -= dt.timedelta(days=1)
        stale = bool(_md and _md < _exp.isoformat())
        if stale: print(f"  [note] openapi 收盤檔仍是 {_md}(應為 {_exp})→ 啟用 MI_INDEX 備援")
    except Exception:
        pass
    if stale or not any(sid in rows for sid in ("2330", "2317", "2454", "2412")):
        for back in range(0, 6):
            dd = TODAY - dt.timedelta(days=back)
            if dd.weekday() >= 5: continue
            mi = _mi_index_day(dd.strftime("%Y%m%d"))
            if mi:
                iso = dd.isoformat()
                for sid, (o2, h2, l2, c2, v2) in mi.items():
                    rows.setdefault(sid, (iso, o2, h2, l2, c2, v2))
                print(f"  [備援] STOCK_DAY_ALL 無上市資料 → 改用 MI_INDEX {iso}:{len(mi)} 檔")
                break
    if not rows: return
    # 官方資料日期(多數列相同,取眾數;缺日期欄則用今天/週五)
    from collections import Counter
    ds = Counter(d for d, *_ in rows.values() if d)
    day = ds.most_common(1)[0][0] if ds else (
        TODAY.isoformat() if TODAY.weekday() < 5 else None)
    if not day: return
    fixed = 0
    born = 0
    for c in comps:
        sid = c["id"]
        e = hist.get(sid)
        r = rows.get(sid)
        if not r: continue
        if not e or not e.get("d"):
            hist[sid] = {"d": [], "o": []}       # 缺檔股:官方資料直接開檔,K線逐日長大(不等 Yahoo)
            e = hist[sid]; born += 1
        elif e["d"][-1] >= day:
            continue                             # 已是最新,不用補
        d2, o2, h2, l2, c2, v2 = r
        append_bar(hist, sid, d2 or day, o2, h2, l2, c2, v2)
        fixed += 1
    print(f"  官方日行情續寫:{fixed} 檔(交易日 {day}{f'、新開檔 {born}' if born else ''})")

# ═══════════════ 美股價格(批次)═══════════════
def _stooq_hist(sym, host):
    """Stooq 日K CSV → {"d":[],"o":[]} 或 None。"""
    d1 = (TODAY - dt.timedelta(days=380)).strftime("%Y%m%d")
    df = pd.read_csv(StringIO(requests.get(
        f"https://{host}/q/d/l/?s={sym.lower()}.us&d1={d1}&d2={TODAY:%Y%m%d}&i=d",
        headers=UA, timeout=20).text))
    if "Close" not in df.columns or len(df) < 15:
        return None
    e = {"d": [], "o": []}
    for _, r in df.tail(KEEP_BARS).iterrows():
        e["d"].append(str(r["Date"])[:10])
        e["o"].append([round(float(r["Open"]), 2), round(float(r["High"]), 2),
                       round(float(r["Low"]), 2), round(float(r["Close"]), 2),
                       int(r.get("Volume") or 0)])
    return e


def _yahoo_chart_hist(sym):
    """Yahoo v8 chart 日K(僅美股最後備援;台股維持零 Yahoo)→ {"d":[],"o":[]} 或 None。"""
    j = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                 {"range": "1y", "interval": "1d", "includeAdjustedClose": "false"}, timeout=25)
    try:
        r0 = j["chart"]["result"][0]
        ts = r0.get("timestamp") or []
        q = r0["indicators"]["quote"][0]
        e = {"d": [], "o": []}
        try:                                                     # r1128:美股盤中跑到的最後一根是「進行中」的半根 K → 不收,免得被當成完整收盤
            from zoneinfo import ZoneInfo
            _et = dt.datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            _et = dt.datetime.utcnow() - dt.timedelta(hours=4)
        _skip_today = _et.hour * 60 + _et.minute < 16 * 60 + 10
        for i, t in enumerate(ts):
            c2 = q["close"][i]
            if c2 is None: continue
            d2 = dt.datetime.utcfromtimestamp(t - 5 * 3600).date().isoformat()   # 收盤日以美東近似
            if _skip_today and d2 >= _et.date().isoformat(): continue
            o2 = q["open"][i] or c2; h2 = q["high"][i] or max(o2, c2); l2 = q["low"][i] or min(o2, c2)
            e["d"].append(d2)
            e["o"].append([round(float(o2), 2), round(float(h2), 2), round(float(l2), 2),
                           round(float(c2), 2), int(q["volume"][i] or 0)])
        return e if len(e["d"]) >= 15 else None
    except Exception:
        return None


def update_us_prices(hist, us_comps):
    """r705 美股日K:增量制(K 已到最近交易日的直接略過)+ 三段備援:
    stooq.com → stooq.pl 鏡像 → Yahoo v8 chart(僅美股、預設由 US_YAHOO_FALLBACK 控制,台股維持零 Yahoo)。
    r704 稽核發現:美股 537 檔全部停在 08-17——Stooq 封鎖 GitHub IP 後沒有任何備援,K 線悄悄停更八個交易日。
    每輪最多處理 US_MAX_PER_RUN 檔(預設 250),其餘下一班接力;連續失敗會自動換源,不再整輪空轉。"""
    yah_ok = os.environ.get("US_YAHOO_FALLBACK", "1") == "1"
    cap = int(os.environ.get("US_MAX_PER_RUN", "250") or 250)
    # 最近一個「應該要有」的美股交易日(美東,今天的 K 常要台北早上才齊,寬限 1 天)
    exp = TODAY - dt.timedelta(days=1)
    while exp.weekday() >= 5: exp -= dt.timedelta(days=1)
    stale = [c for c in us_comps
             if ((hist.get(c["id"]) or {}).get("d") or ["0000"])[-1] < exp.isoformat()]
    fresh = len(us_comps) - len(stale)
    if not stale:
        print(f"  美股價格:{fresh} 檔皆為最新({exp}),免抓"); return
    stale = stale[:cap]
    # r1088:時間預算 + 壞掉的來源整輪停用。
    #   事故:10/13 白天兩班「②價格」各跑 8,400 秒(2 小時 20 分)——美股 250 檔每檔 ~33 秒:stooq 連線掛到 20 秒逾時、
    #         Yahoo 429 再重試三次,一檔接一檔沒完沒了;整班拖到盤中才做報價快照,連帶把當日走勢蓋掉。
    #   改成:①整段最多 US_TIME_BUDGET_SEC(預設 15 分鐘),時間到就收手,剩下的下一班接力(本來就是增量制);
    #         ②任一來源連續 15 檔失敗就整輪停用(原本只有 stooq.com 有這個保護),三個都停用就直接收工。
    budget = int(os.environ.get("US_TIME_BUDGET_SEC", "900") or 900)
    t_us0 = time.time()
    srcs = ["stooq.com", "stooq.pl"] + (["yahoo"] if yah_ok else [])
    cfail = {s: 0 for s in srcs}                   # 各來源「連續」失敗檔數;成功一次歸零
    dead = set()                                   # 本輪已停用的來源
    n1 = n2 = n3 = 0
    left = 0
    n_old = {}; cstale = {}; lag = set()           # r1118:各來源「有資料但沒到應到日」的檔數(診斷用)/連續停舊日計數/本輪略過的落後來源
    for i, c in enumerate(stale):
        if time.time() - t_us0 > budget:
            left = len(stale) - i
            print(f"  [note] 美股價格:已用 {int(time.time() - t_us0)} 秒超過預算 {budget} 秒,剩 {left} 檔留給下一班(來源慢或被擋時不拖累整班)")
            break
        if all((s in dead or s in lag) for s in srcs):
            left = len(stale) - i
            print(f"  [warn] 美股價格:三個來源都連續失敗已停用,剩 {left} 檔留給下一班")
            break
        sym = c["id"]
        e = None; src = None
        for s in srcs:                             # 每檔級聯:stooq.com → stooq.pl 鏡像 → Yahoo(已停用的來源直接跳過)
            if s in dead or s in lag: continue
            try:
                e2 = _yahoo_chart_hist(sym) if s == "yahoo" else _stooq_hist(sym, s)
            except Exception:
                e2 = None
            if e2 is not None:
                cfail[s] = 0
                if e is None or e2["d"][-1] > e["d"][-1]: e = e2; src = s
                if e2["d"][-1] >= exp.isoformat(): cstale[s] = 0; break      # 已到應到日 → 不用再問下一個來源
                n_old[s] = n_old.get(s, 0) + 1                # r1118:來源有回但還停在前一天(Stooq 美股日線台北早上還沒更新)→ 續問下一個來源
                cstale[s] = cstale.get(s, 0) + 1
                if cstale[s] >= 10 and s != srcs[-1]:
                    lag.add(s); print(f"  [note] {s} 連續 10 檔都還停在 {e2['d'][-1]}(未到應到日 {exp})→ 本輪之後直接問下一個來源")
                elif cstale[s] >= 10:
                    lag.add(s); print(f"  [note] {s} 連續 10 檔都還停在 {e2['d'][-1]}(Yahoo 台北早上 8 點多還沒換日,11:30 那班會補)→ 本輪收工,不再逐檔空抓")
                continue
            cfail[s] += 1
            if cfail[s] >= 15:
                dead.add(s)
                print(f"  [note] {s} 連續 15 檔失敗 → 本輪之後不再試這個來源" + ("(直接走 stooq.pl 鏡像)" if s == "stooq.com" else ""))
        if src == "stooq.com": n1 += 1
        elif src == "stooq.pl": n2 += 1
        elif src == "yahoo": n3 += 1
        if e is not None:
            old = hist.get(sym) or {"d": [], "o": []}
            if not old["d"] or e["d"][-1] >= old["d"][-1]:
                m = dict(zip(old["d"], old["o"])); m.update(dict(zip(e["d"], e["o"])))
                ks = sorted(m)[-KEEP_BARS:]
                hist[sym] = {"d": ks, "o": [m[k] for k in ks]}
        time.sleep(0.35)
    done = n1 + n2 + n3
    n_new = sum(1 for c in stale if ((hist.get(c["id"]) or {}).get("d") or ["0000"])[-1] >= exp.isoformat())
    print(f"  美股價格:更新 {done}/{len(stale) - left} 檔(stooq {n1}、鏡像 {n2}、Yahoo備援 {n3};最新免抓 {fresh};應到 {exp},到位 {n_new};"
          f"來源停在舊日 {n_old or '無'};耗時 {int(time.time() - t_us0)} 秒{f'、未處理 {left} 檔' if left else ''})")
    if done == 0:
        print("  [warn] 美股三個來源全數失敗——K 線將持續停更,請檢查來源封鎖狀況")

def fetch_rev_mops_live():
    """MOPS 當月即時彙總:公司 1~10 日陸續申報,申報當天此頁就有(上市+上櫃)。"""
    out = {}
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    y, m = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)
    roc = y - 1911
    for mk in ("sii", "otc"):
        for sfx in ("0", "1"):   # 0=國內公司、1=KY(國外)公司 —— 兩頁都要抓,否則 KY 股永遠沒即時營收
            try:
                u = f"https://mops.twse.com.tw/nas/t21/{mk}/t21sc03_{roc}_{m}_{sfx}.html"
                r = requests.get(u, headers={**UA, "Referer": "https://mops.twse.com.tw/"}, timeout=20)
                if r.status_code != 200 or len(r.content) < 2000:
                    continue
                html = r.content.decode("big5", errors="ignore")
                tabs = pd.read_html(StringIO(html))
                n0 = len(out)
                for df in tabs:
                    cols = ["".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in df.columns]
                    def ci(*pats):
                        return next((i for i, c in enumerate(cols) if all(p in c for p in pats)), None)
                    i_id  = ci("公司", "代號")
                    i_yoy = ci("去年同月", "增減")
                    i_amt = ci("當月營收")
                    if None in (i_id, i_yoy): continue
                    for _, row in df.iterrows():
                        sid = str(row.iloc[i_id]).strip()
                        if not (sid.isdigit() and 4 <= len(sid) <= 6): continue
                        yoy = numf(row.iloc[i_yoy])
                        if yoy is None: continue
                        amt = numf(row.iloc[i_amt]) if i_amt is not None else None
                        out[sid] = (yoy, f"{y}-{m:02d}", amt)
                if len(out) > n0:
                    print(f"  MOPS 即時營收({mk}/{sfx} {y}-{m:02d}):+{len(out)-n0} 家")
            except Exception as e:
                print(f"  [warn] MOPS 即時營收({mk}/{sfx}): {e}")
    return out

def fetch_rev_finmind_bulk():
    """FinMind 上月營收全市場備援(第三來源):MOPS 常封鎖 GitHub 海外 IP,
    此路徑用單月 date-only 查詢 + 去年同月自算 YoY;若方案不支援(回空)則安靜略過。"""
    out = {}
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    y, m = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)

    def _month(yy, mm2):
        # r1061:FinMind 的 date 是「公布那個月」(8 月營收 date=9/1)→ 查「下個月」的 date,再用 revenue_year/revenue_month 核對,
        #        舊版查同月 date 會把 8 月營收標成 9 月,造成網站月營收重複、9 月=8 月的錯誤
        ny, nm2 = (yy, mm2 + 1) if mm2 < 12 else (yy + 1, 1)
        params = {"dataset": "TaiwanStockMonthRevenue",
                  "start_date": f"{ny}-{nm2:02d}-01",
                  "end_date": f"{ny}-{nm2:02d}-28"}
        tok = os.environ.get("FINMIND_TOKEN", "")
        if tok: params["token"] = tok
        j = get_json("https://api.finmindtrade.com/api/v4/data", params=params, timeout=60)
        rows = j.get("data") if isinstance(j, dict) else None
        d = {}
        for r in rows or []:
            sid = str(r.get("stock_id", "")).strip()
            rv = numf(r.get("revenue"))
            try:
                if r.get("revenue_month") is not None and (int(r.get("revenue_year")), int(r.get("revenue_month"))) != (yy, mm2): continue
            except Exception: pass
            if sid and rv:
                d[sid] = rv
        return d

    try:
        cur = _month(y, m)
        if not cur:
            return out
        prv = _month(y - 1, m)
        ym = f"{y}-{m:02d}"
        for sid, rv in cur.items():
            p = prv.get(sid)
            if p:
                out[sid] = (round((rv / p - 1) * 100, 2), ym, rv / 1000.0)  # FinMind 為元 → 千元對齊官方
        if out:
            print(f"  FinMind 營收備援({ym}):{len(out)} 家")
    except Exception as e:
        print(f"  [warn] FinMind 營收備援: {e}")
    return out

def fetch_rev_bulk():
    out = {}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"):
        try:
            arr = get_json(url, timeout=60)
            keys = list(arr[0].keys())
            k_id  = next((k for k in keys if "代號" in k), None)
            k_yoy = next((k for k in keys if "去年同月增減" in k), None)
            k_ym  = next((k for k in keys if "資料年月" in k), None)
            k_amt = next((k for k in keys if k.endswith("當月營收") and "去年" not in k and "上月" not in k), None)
            for r in arr:
                sid, yoy = str(r.get(k_id, "")).strip(), numf(r.get(k_yoy))
                if sid and yoy is not None:
                    ym = "".join(ch for ch in str(r.get(k_ym, "")) if ch.isdigit())
                    if len(ym) >= 5:  # 民國 11405 → 2025-05;若已是西元則直接切
                        y = int(ym[:-2])
                        ym = f"{y + 1911 if y < 1900 else y}-{ym[-2:]}"
                    out[sid] = (yoy, ym, numf(r.get(k_amt)) if k_amt else None)
        except Exception as e:
            print(f"  [warn] 營收彙總: {e}")
    live = fetch_rev_mops_live()
    n_new = 0
    for sid, v in live.items():
        cur = out.get(sid)
        if not cur or v[1] > cur[1]:   # 只用「更新的月份」覆蓋
            out[sid] = v; n_new += 1
    # 第三來源:MOPS 抓不到或只抓到部分(海外IP被擋/KY頁缺漏)時,由 FinMind 補上月即時營收
    now8 = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    py, pm = (now8.year, now8.month - 1) if now8.month > 1 else (now8.year - 1, 12)
    want = f"{py}-{pm:02d}"
    cov = sum(1 for v in out.values() if v[1] >= want)
    if out and cov < len(out) * 0.9:   # 上月覆蓋率不足 → 啟動備援補洞
        fm = fetch_rev_finmind_bulk()
        for sid, v in fm.items():
            cur = out.get(sid)
            if not cur or v[1] > cur[1]:
                out[sid] = v; n_new += 1
    print(f"  月營收:{len(out)} 家(其中上月即時 {n_new} 家)")
    return out

def fetch_tdcc_bulk():
    try:
        r = requests.get("https://opendata.tdcc.com.tw/getOD.ashx?id=1-5",
                         headers=UA, timeout=180)
        df = pd.read_csv(StringIO(r.text), dtype=str)
        col_date = next(c for c in df.columns if "日期" in c)
        col_id   = next(c for c in df.columns if "代號" in c)
        col_lv   = next(c for c in df.columns if "分級" in c)
        col_pc   = next(c for c in df.columns if "比例" in c)
        date = str(df[col_date].iloc[0])
        big = df[df[col_lv].astype(str).str.strip().isin(["12","13","14","15"])].copy()
        big[col_pc] = pd.to_numeric(big[col_pc], errors="coerce")
        out = big.groupby(big[col_id].str.strip())[col_pc].sum().round(2).to_dict()
        print(f"  TDCC 大戶:{len(out)} 檔,資料日期 {date}")
        return out, date
    except Exception as e:
        print(f"  [warn] TDCC: {e}")
        return {}, ""

def prev_q(q):
    y, s = int(q[:4]), int(q[-1])
    return f"{y-1}Q4" if s == 1 else f"{y}Q{s-1}"

def fetch_margin_bulk():
    """最新一季營益分析(毛利率/營益率/稅後純益率/營收)。來源:證交所+櫃買 OpenAPI(僅最新季)。"""
    out = {}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap17_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap17_O"):
        try:
            arr = get_json(url, timeout=60)
            keys = list(arr[0].keys())
            k_id  = next((k for k in keys if "代號" in k), None)
            k_y   = next((k for k in keys if "年度" in k), None)
            k_s   = next((k for k in keys if "季" in k), None)
            k_rev = next((k for k in keys if k.strip().startswith("營業收入") and "%" not in k and "/" not in k), None)
            k_gm  = next((k for k in keys if "毛利率" in k), None)
            k_om  = next((k for k in keys if "營業利益率" in k), None)
            k_nm  = next((k for k in keys if "稅後純益率" in k), None)
            if None in (k_id, k_gm, k_om, k_nm): continue
            for r in arr:
                sid = str(r.get(k_id, "")).strip()
                gm, om, nm = numf(r.get(k_gm)), numf(r.get(k_om)), numf(r.get(k_nm))
                if not sid or None in (gm, om, nm): continue
                y = int(numf(r.get(k_y)) or 0)
                y = y + 1911 if 0 < y < 1900 else y
                s_ = int(numf(r.get(k_s)) or 0)
                if not (y > 1900 and 1 <= s_ <= 4): continue
                out[sid] = (f"{y}Q{s_}", gm, om, nm, numf(r.get(k_rev)))
            _diag("營益分析openapi", url, 200, len(out))
        except Exception as e:
            print(f"  [warn] 營益分析: {e}")
            _diag("營益分析openapi", url, -1, 0, e)
    print(f"  營益分析(三率):{len(out)} 家")
    return out

def fetch_margin_mops(year, season):
    """歷史季別營益彙總。GitHub 機房常被 MOPS 擋——依序輪試:
    mopsov 舊ajax → mops 舊ajax → mops 新版 JSON API,任一成功即回。"""
    out = {}
    y_roc, ss = str(year - 1911), f"{season:02d}"
    def _absorb_df(df):
        n0 = len(out)
        cols = [str(c) for c in df.columns]
        if not any("毛利率" in c for c in cols): return 0
        c_id = next(c for c in df.columns if "代號" in str(c))
        c_gm = next(c for c in df.columns if "毛利率" in str(c))
        c_om = next(c for c in df.columns if "營業利益率" in str(c))
        c_nm = next(c for c in df.columns if "稅後純益率" in str(c))
        c_rv = next((c for c in df.columns if str(c).strip().startswith("營業收入") and "%" not in str(c) and "/" not in str(c)), None)
        for _, row in df.iterrows():
            sid = str(row[c_id]).strip()
            if not (sid.isdigit() and len(sid) == 4): continue
            gm, om, nm = numf(row[c_gm]), numf(row[c_om]), numf(row[c_nm])
            if None in (gm, om, nm): continue
            out[sid] = (gm, om, nm, numf(row[c_rv]) if c_rv is not None else None)
        return len(out) - n0
    for typek in ("sii", "otc"):
        got = 0
        for host in ("mopsov.twse.com.tw", "mops.twse.com.tw"):   # 舊 ajax(HTML 表格)
            if got: break
            try:
                r = requests.post(f"https://{host}/mops/web/ajax_t163sb06",
                    data={"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1",
                          "isQuery": "Y", "TYPEK": typek, "year": y_roc, "season": ss},
                    headers={**UA, "Referer": f"https://{host}/mops/web/t163sb06"}, timeout=60)
                for df in pd.read_html(StringIO(r.text)):
                    got += _absorb_df(df)
            except Exception as e:
                print(f"    [warn] {host} {typek} {year}Q{season}: {str(e)[:80]}")
            time.sleep(1.2)
        if not got:                                                # 新版 JSON API
            try:
                r = requests.post("https://mops.twse.com.tw/mops/api/t163sb06",
                    json={"year": y_roc, "season": ss, "TYPEK": typek},
                    headers={**UA, "Accept": "application/json"}, timeout=60)
                j = r.json()
                def _walk(o, depth=0):
                    nonlocal got
                    if depth > 4: return
                    if isinstance(o, list) and o and isinstance(o[0], dict):
                        ks = list(o[0].keys())
                        kk = lambda *ns: next((x for x in ks if all(n in x for n in ns)), None)
                        k_id, k_gm = kk("代號"), kk("毛利率")
                        k_om, k_nm, k_rv = kk("營業利益率"), kk("稅後純益率"), next((x for x in ks if str(x).strip().startswith("營業收入") and "%" not in str(x) and "/" not in str(x)), None)
                        if k_id and k_gm and k_om and k_nm:
                            for r0 in o:
                                sid = str(r0.get(k_id, "")).strip()
                                gm, om, nm = numf(r0.get(k_gm)), numf(r0.get(k_om)), numf(r0.get(k_nm))
                                if sid.isdigit() and len(sid) == 4 and None not in (gm, om, nm):
                                    out[sid] = (gm, om, nm, numf(r0.get(k_rv)) if k_rv else None)
                                    got += 1
                            return
                    if isinstance(o, dict):
                        for v in o.values(): _walk(v, depth + 1)
                    elif isinstance(o, list):
                        for v in o[:5]: _walk(v, depth + 1)
                _walk(j)
            except Exception as e:
                print(f"    [warn] mops新API {typek} {year}Q{season}: {str(e)[:80]}")
        if not got:   # 第四層:借道代理 POST——自家 Cloudflare Worker 第一路(repo 的 proxy.json)
            import urllib.parse as _up
            target = "https://mopsov.twse.com.tw/mops/web/ajax_t163sb06"
            _pxs = []
            # Worker 已停用:proxy.json 不存在屬正常,只用公共代理
            try:
                import os as _os
                if _os.path.exists("proxy.json"):
                    _pu = json.load(open("proxy.json", encoding="utf-8")).get("url", "").strip()
                    if _pu.startswith("https://"):
                        _pxs.append(lambda u, _p=_pu: _p + "/?url=" + _up.quote(u, safe=""))
            except Exception:
                pass
            _pxs += [lambda u: "https://corsproxy.io/?url=" + _up.quote(u, safe=""),
                     lambda u: "https://api.codetabs.com/v1/proxy?quest=" + _up.quote(u, safe="")]
            for mk_proxy in _pxs:
                if got: break
                try:
                    r = requests.post(mk_proxy(target),
                        data={"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1",
                              "isQuery": "Y", "TYPEK": typek, "year": y_roc, "season": ss},
                        headers=UA, timeout=60)
                    if r.ok and "毛利率" in r.text:
                        for df in pd.read_html(StringIO(r.text)):
                            got += _absorb_df(df)
                        if got: print(f"    {typek} {year}Q{season} ← 代理路徑 +{got}")
                except Exception as e:
                    print(f"    [warn] 代理 {typek} {year}Q{season}: {str(e)[:70]}")
                time.sleep(1.5)
        time.sleep(1.5)
    return out

def wayback_margins(want_qs):
    """終極備援:Internet Archive 上 openapi 營益分析(t187ap17)的歷史快照。
    每份快照=存檔當時的「最新季」全市場表 → 依內容年季歸檔,補齊缺季。
    (同 TDCC 大戶回補的成熟套路;涵蓋率取決於快照密度。)"""
    res = {q: {} for q in want_qs}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap17_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap17_O"):
        try:
            cdx = requests.get("https://web.archive.org/cdx/search/cdx",
                params={"url": url, "output": "json", "filter": "statuscode:200",
                        "collapse": "timestamp:6", "from": "2024", "limit": "60"},
                headers=UA, timeout=60).json()
        except Exception as e:
            print(f"    [warn] Wayback CDX {url.split('/')[2]}: {str(e)[:80]}"); continue
        ts_list = [x[1] for x in cdx[1:]] if cdx and len(cdx) > 1 else []
        print(f"    Wayback {url.split('/')[2]}:{len(ts_list)} 份快照")
        for ts in ts_list:
            try:
                arr = requests.get(f"https://web.archive.org/web/{ts}id_/{url}",
                                   headers=UA, timeout=120).json()
            except Exception:
                continue
            if not (isinstance(arr, list) and arr and isinstance(arr[0], dict)): continue
            ks = list(arr[0].keys())
            kk = lambda *ns: next((x for x in ks if all(n in x for n in ns)), None)
            k_id, k_y, k_s = kk("代號"), kk("年度"), kk("季")
            k_gm, k_om, k_nm, k_rv = kk("毛利率"), kk("營業利益率"), kk("稅後純益率"), next((x for x in ks if str(x).strip().startswith("營業收入") and "%" not in str(x) and "/" not in str(x)), None)
            if None in (k_id, k_gm, k_om, k_nm): continue
            n0 = sum(len(d) for d in res.values())
            for r0 in arr:
                sid = str(r0.get(k_id, "")).strip()
                gm, om, nm = numf(r0.get(k_gm)), numf(r0.get(k_om)), numf(r0.get(k_nm))
                if not sid or None in (gm, om, nm): continue
                y = int(numf(r0.get(k_y)) or 0); y = y + 1911 if 0 < y < 1900 else y
                s_ = int(numf(r0.get(k_s)) or 0)
                q = f"{y}Q{s_}"
                if q in res and sid not in res[q]:
                    res[q][sid] = (gm, om, nm, numf(r0.get(k_rv)))
            n1 = sum(len(d) for d in res.values())
            if n1 > n0: print(f"      快照 {ts[:8]}:+{n1-n0} 筆")
            time.sleep(1)
    return {q: d for q, d in res.items() if d}

_FM_EPS = {}
_FM_Q = {}
def fm_margin_quarter_cached(q):
    if q not in _FM_Q: _FM_Q[q] = fm_margin_quarter(q)
    return _FM_Q[q]

def ytd_to_quarter(e, q, gm, om, nm, rv):
    """r1128:證交所/櫃買 openapi 的「營益分析」是『資料截止季度』的累計值(Q2 = 上半年、Q3 = 前三季),
       但歷史季(FinMind)是單季 → 2330 2026Q2 營收被記成 2.4 兆、季營收年增 +157%、ROE 多算一季。
       用已存的同年前幾季(單季)把累計拆回單季;前幾季不齊就回 None(由呼叫端改用 FinMind 或跳過)。"""
    y, s_ = int(q[:4]), int(q[-1])
    if s_ == 1: return (gm, om, nm, rv)
    if rv is None: return None
    fq = e.get("fq") or []; idx = {fq[i]: i for i in range(len(fq))}
    prevq = [f"{y}Q{i}" for i in range(1, s_)]
    qr, G, O, N = (e.get("qr") or []), (e.get("gm") or []), (e.get("om") or []), (e.get("nm") or [])
    try:
        if not all(p in idx and qr[idx[p]] is not None for p in prevq): return None
        if any(qr[idx[p]] >= rv for p in prevq): return None     # 前幾季任何一季 ≥ 累計值 → 存的不是單季,不能拆
        rv_prev = sum(qr[idx[p]] for p in prevq)
        rv_q = rv - rv_prev
        if rv_q <= 0 or rv_prev <= 0: return None
        def one(M, cur):
            if cur is None or any(M[idx[p]] is None for p in prevq): return None
            return round((rv * cur - sum(qr[idx[p]] * M[idx[p]] for p in prevq)) / rv_q, 2)
        return (one(G, gm), one(O, om), one(N, nm), round(rv_q, 1))
    except Exception:
        return None

def fm_margin_quarter(q):
    """FinMind 綜合損益表(date-only,日期=季底)→ 自算三率。
       GH Actions 直連 MOPS 被擋、Wayback 又無該季快照時,這是唯一實證可通的歷史季報來源。
       欄位以候選清單模糊對應,方案不支援 date-only 時回空、安靜略過。"""
    y, s = int(q[:4]), int(q[-1])
    dstr = f"{y}-{[0,3,6,9,12][s]:02d}-{[0,31,30,30,31][s]}"
    out = {}
    try:
        rows = _fm_raw({"dataset": "TaiwanStockFinancialStatements",
                        "start_date": dstr, "end_date": dstr}, f"財報 {q}") or []
        agg = {}
        for r in rows:
            sid = str(r.get("stock_id", "")).strip()
            t = str(r.get("type", ""))
            v = numf(r.get("value"))
            if sid and t and v is not None:
                agg.setdefault(sid, {})[t] = v
        def pick(m, *cands):
            for c in cands:
                if c in m: return m[c]
            return None
        for sid, m in agg.items():
            rv = pick(m, "Revenue", "OperatingRevenue")
            if not rv or rv <= 0: continue
            gp = pick(m, "GrossProfit")
            oi = pick(m, "OperatingIncome")
            ni = pick(m, "IncomeAfterTaxes", "IncomeAfterTax", "NetIncome",
                      "EquityAttributableToOwnersOfParent")
            if None in (gp, oi, ni): continue
            out[sid] = (round(gp / rv * 100, 2), round(oi / rv * 100, 2),
                        round(ni / rv * 100, 2), round(rv / 1e6, 1))   # qr 對齊百萬元
            eps = pick(m, "EPS", "BasicEarningsPerShare")
            if eps is not None: _FM_EPS[(q, sid)] = round(eps, 2)        # r1128:單季 EPS 也留著(openapi 的是累計)
    except Exception as e:
        print(f"    [warn] FinMind 財報 {q}: {str(e)[:70]}")
    time.sleep(1.0)
    return out

def append_margins(chips, cur):
    """把季度三率寫入籌碼歷史(fq/gm/om/nm/qr,保留8季)。
    歷史深度不足(如剛上線只有最新一季)→ 向 MOPS 逐季回補八季(伺服器端直連,無CORS問題);
    深度足夠 → 例行檢查上一季即可。回補為一次性成本(約2~4分鐘),補齊後不再觸發。"""
    if not cur: return
    q_now = max(v[0] for v in cur.values())
    depths = [len(chips.get(sid, {}).get("fq") or []) for sid in cur]
    med = sorted(depths)[len(depths) // 2] if depths else 0
    if med < 7:
        qs, q = [], q_now
        for _ in range(8):
            q = prev_q(q); qs.append(q)
        print(f"  季報三率深度不足(中位數 {med} 季),逐季回補 {qs[-1]} ~ {qs[0]}(FinMind→MOPS)…")
        for pq in qs:
            have = sum(1 for sid in cur if pq in (chips.get(sid, {}).get("fq") or []))
            if have >= 200:
                print(f"    {pq}:已有 {have} 家,跳過"); continue
            prev = fm_margin_quarter(pq)                   # FinMind 歷史季 = 單季(實測)
            mp2 = {}
            if len(prev) >= 200:
                print(f"    {pq}:FinMind 回補 {len(prev)} 家")
            else:
                y, s_ = int(pq[:4]), int(pq[-1])
                mp2 = {k: v for k, v in fetch_margin_mops(y, s_).items() if k not in prev}
                print(f"    {pq}:FinMind {len(prev)} 家 + MOPS {len(mp2)} 家(MOPS 是累計,Q2 起拆單季)")
            for sid, (gm, om, nm, rv) in prev.items():
                _put_margin(chips.setdefault(sid, {}), pq, gm, om, nm, rv)
            _n_ok = 0
            for sid, (gm, om, nm, rv) in mp2.items():      # r1137:MOPS 營益分析是年初至今累計 → 只在能拆回單季時才寫(原本直接當單季寫入)
                conv = ytd_to_quarter(chips.setdefault(sid, {}), pq, gm, om, nm, rv)
                if conv: _put_margin(chips[sid], pq, *conv); _n_ok += 1
            if mp2: print(f"    {pq}:MOPS 拆單季成功 {_n_ok}/{len(mp2)} 家")
            time.sleep(2)
        # 仍缺的季 → Wayback 快照終極備援(一次掃描補全部缺季)
        missing = [pq for pq in qs
                   if sum(1 for sid in cur if pq in (chips.get(sid, {}).get("fq") or [])) < 200]
        if missing:
            print(f"  MOPS 未補齊 {len(missing)} 季({','.join(missing)}),改走 Wayback 快照…")
            wb = wayback_margins(missing)
            for pq in sorted(wb):                           # r1137:Wayback 快照是 openapi 累計值 → 依季序拆單季,拆不了就不寫
                data = wb[pq]; _n_ok = 0
                for sid, (gm, om, nm, rv) in data.items():
                    conv = ytd_to_quarter(chips.setdefault(sid, {}), pq, gm, om, nm, rv)
                    if conv: _put_margin(chips[sid], pq, *conv); _n_ok += 1
                print(f"    {pq}:Wayback 回補 {_n_ok}/{len(data)} 家(累計拆單季)")
            still = [pq for pq in missing if pq not in wb]
            if still:
                print(f"  [warn] 仍缺 {','.join(still)}(Archive 無該季快照)——"
                      f"這些季度無零成本來源,將隨未來季報公布自然累積。")
    else:
        pq = prev_q(q_now)
        have_prev = sum(1 for sid in cur if pq in (chips.get(sid, {}).get("fq") or []))
        if have_prev < 200:
            print(f"  上一季三率資料不足({have_prev} 家),回補 {pq}(FinMind→MOPS)…")
            prev = fm_margin_quarter(pq)
            mp2 = {}
            if len(prev) < 200:
                y, s_ = int(pq[:4]), int(pq[-1])
                mp2 = {k: v for k, v in fetch_margin_mops(y, s_).items() if k not in prev}
            print(f"  回補結果:FinMind {len(prev)} 家 + MOPS {len(mp2)} 家")
            for sid, (gm, om, nm, rv) in prev.items():
                _put_margin(chips.setdefault(sid, {}), pq, gm, om, nm, rv)
            for sid, (gm, om, nm, rv) in mp2.items():      # r1137:MOPS 累計 → 拆單季
                conv = ytd_to_quarter(chips.setdefault(sid, {}), pq, gm, om, nm, rv)
                if conv: _put_margin(chips[sid], pq, *conv)
    # r1128:最新季(openapi)是累計值 → 先用 FinMind 單季;沒有的用同年前幾季拆回單季;都不行就不寫(寧缺勿錯)
    # r1133 實測:FinMind「全市場 date-only」查詢在最新一季也回累計值(2330 2026Q2 營收 2.40 兆 = openapi 同值),
    #   只有 EPS 是單季;個股 data_id 查詢才是單季 → FinMind 值只有在「跟 openapi 累計值明顯不同」時才當單季採用
    fmq = fm_margin_quarter_cached(q_now) if cur else {}
    n_fm = n_dv = n_skip = n_cum = 0
    for sid, (q, gm, om, nm, rv) in cur.items():
        e = chips.setdefault(sid, {})
        f = fmq.get(sid) if q == q_now else None
        if f and f[3] and rv and (q[-1] == "1" or f[3] < rv * 0.85):           # ① FinMind 真的是單季才用(單季必定明顯小於同季累計;r1137 原本「差 2% 就算單季」會把口徑差異當單季)
            _put_margin(e, q, *f); n_fm += 1; continue
        if f: n_cum += 1
        conv = ytd_to_quarter(e, q, gm, om, nm, rv)        # ② 累計拆回單季(Q1 本來就是單季)
        if conv is None:
            n_skip += 1
            _drop_cum_margin(e, q, rv)                     # r1133:之前版本已把累計值存進去的 → 拿掉,不留錯值
            continue
        _put_margin(e, q, *conv); n_dv += 1
    print(f"  最新季三率:FinMind 單季 {n_fm} 家(FinMind 也是累計 {n_cum} 家)、累計拆單季 {n_dv} 家、無法拆(先不寫){n_skip} 家")

def _drop_cum_margin(e, q, rv):
    """已存的 q 季營收若跟 openapi 累計值一樣(r1128 之前存進去的)→ 整季拿掉(三率也是累計,一起拿掉)。"""
    fq = e.get("fq") or []
    if q[-1] == "1" or q not in fq or not rv: return
    i = fq.index(q); qr = e.get("qr") or []
    if i < len(qr) and qr[i] and abs(qr[i] - rv) / rv < 0.005:
        for k in ("fq", "gm", "om", "nm", "qr"):
            a = e.get(k)
            if isinstance(a, list) and i < len(a): del a[i]

def _put_margin(e, q, gm, om, nm, rv):
    m = {e["fq"][i]: [e["gm"][i], e["om"][i], e["nm"][i],
                      (e.get("qr") or [None]*len(e["fq"]))[i]]
         for i in range(len(e.get("fq") or []))}
    m[q] = [gm, om, nm, rv]
    qs = sorted(m)[-8:]
    e["fq"] = qs
    e["gm"] = [m[x][0] for x in qs]
    e["om"] = [m[x][1] for x in qs]
    e["nm"] = [m[x][2] for x in qs]
    e["qr"] = [m[x][3] for x in qs]

def _finmind_fut(day):
    """FinMind 期貨法人未平倉(TX 大台 + MTX 小台),一次取 90 天歷史。"""
    start = (dt.datetime.now() - dt.timedelta(days=95)).strftime("%Y-%m-%d")
    for pid in ("TX", "MTX"):
        try:
            j = get_json("https://api.finmindtrade.com/api/v4/data"
                         f"?dataset=TaiwanFuturesInstitutionalInvestors&data_id={pid}&start_date={start}",
                         timeout=40)
            rows = j.get("data") if isinstance(j, dict) else (j if isinstance(j, list) else None)
            if not rows:
                print(f"  [warn] FinMind {pid}:無資料")
                continue
            for r in rows:
                d0 = str(r.get("date", "")).replace("-", "/")
                nm = str(r.get("institutional_investors") or r.get("name") or "")
                try:
                    net = int(float(r.get("long_open_interest_balance_volume", 0))) -                           int(float(r.get("short_open_interest_balance_volume", 0)))
                except Exception:
                    continue
                e = day.setdefault(d0, {})
                if pid == "TX":
                    if "外資" in nm: e["fx"] = net
                    elif "投信" in nm: e["it"] = net
                    elif "自營" in nm: e["dl"] = net
                else:
                    if any(k in nm for k in ("外資", "投信", "自營")):
                        e["mtx"] = e.get("mtx", 0) + net
            print(f"  [info] FinMind {pid}:{len(rows)} 列")
        except Exception as e2:
            print(f"  [warn] FinMind {pid}: {e2}")

def _taifex_csv_fallback():
    """期交所傳統下載端點:三大法人+大額交易人(近10個交易日回填)。"""
    day = {}
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    dates = []
    d0 = today
    while len(dates) < 10:
        if d0.weekday() < 5:
            dates.append(d0.strftime("%Y/%m/%d"))
        d0 -= dt.timedelta(days=1)
    import csv as _csv, io as _io
    def dl(url, form):
        r = requests.post(url, data=form, headers=UA, timeout=15)
        r.raise_for_status()
        txt = None
        for enc in ("utf-8-sig", "big5", "cp950", "utf-8"):
            try: txt = r.content.decode(enc); break
            except Exception: continue
        if txt is None: txt = r.text
        return list(_csv.reader(_io.StringIO(txt)))
    # 三大法人(依商品)
    ok1 = 0
    for qd in dates:
        try:
            rows = dl("https://www.taifex.com.tw/cht/3/futContractsDateDown",
                     {"queryType": "1", "goDay": "", "doQuery": "1",
                      "dateaddcnt": "", "queryDate": qd, "commodityId": ""})
            rows = [r for r in rows if r and any(c.strip() for c in r)]
            if len(rows) < 2:
                if ok1 == 0 and qd == dates[0]:
                    print(f"  [debug] 法人端點回應過短:{rows[:1]}")
                continue
            hdr = rows[0]
            def col(*ns):
                return next((i for i, h in enumerate(hdr) if all(n in h for n in ns)), None)
            ci_d, ci_p, ci_i = col("日期"), col("商品"), col("身")
            ci_net = col("多空", "未平倉", "淨額") or col("多空未平倉口數淨額")
            if None in (ci_d, ci_p, ci_i, ci_net):
                if ok1 == 0 and qd == dates[0]:
                    print(f"  [debug] 法人表頭無法配對:{hdr[:16]}")
                continue
            fday = {}   # 單檔內解析,跨檔以「覆蓋」合併(同日重複下載不會重複累加)
            for r0 in rows[1:]:
                if len(r0) <= ci_net: continue
                dte, prod, ident = r0[ci_d].strip(), r0[ci_p].strip(), r0[ci_i].strip()
                try: net = int(float(r0[ci_net].replace('"', '').replace(",", "")))
                except Exception: continue
                e = fday.setdefault(dte, {})
                if "臺股期貨" in prod and "小型" not in prod and "微型" not in prod:
                    if "外資" in ident: e["fx"] = net
                    elif "投信" in ident: e["it"] = net
                    elif "自營" in ident: e["dl"] = net
                if "小型臺指" in prod and any(n in ident for n in ("外資", "投信", "自營")):
                    e["mtx"] = e.get("mtx", 0) + net
            for dte, e in fday.items():
                day.setdefault(dte, {}).update(e)
            ok1 += 1
        except Exception:
            pass
        time.sleep(0.4)
    # 大額交易人(回填 45 個交易日,含特定法人獨立列)
    dates2 = []
    d0 = today
    while len(dates2) < 45:
        if d0.weekday() < 5:
            dates2.append(d0.strftime("%Y/%m/%d"))
        d0 -= dt.timedelta(days=1)
    ok2 = 0
    for qd in dates2:
        try:
            rows = dl("https://www.taifex.com.tw/cht/3/largeTraderFutDown",
                     {"queryStartDate": qd, "queryEndDate": qd})
            rows = [r for r in rows if r and any(c.strip() for c in r)]
            if len(rows) < 2: continue
            hdr = rows[0]
            def col(*ns):
                return next((i for i, h in enumerate(hdr) if all(n in h for n in ns)), None)
            ci_d, ci_c, ci_m = col("日期"), col("契約"), col("月份") if col("月份") is not None else col("週別")
            # 十大(全部)買賣:排除「特定」欄
            ci_b = next((i for i,h in enumerate(hdr) if "十大" in h and "買" in h and "特定" not in h), None)
            ci_s = next((i for i,h in enumerate(hdr) if "十大" in h and "賣" in h and "特定" not in h), None)
            # 十大特定法人:獨立欄位格式
            ci_pb = next((i for i,h in enumerate(hdr) if "十大" in h and "特定" in h and "買" in h), None)
            ci_ps = next((i for i,h in enumerate(hdr) if "十大" in h and "特定" in h and "賣" in h), None)
            ci_t = col("類別")   # 「交易人類別」列格式
            if None in (ci_d, ci_c, ci_b, ci_s):
                continue
            if ok2 == 0:
                print(f"  [debug] 大額表頭(成功日 {qd}):{hdr}")
                print(f"  [debug] 首列樣本:{rows[1][:10] if len(rows)>1 else '無'}")
            import re as _r2
            def num(v):
                m = _r2.match(r"\s*\"?([\d,]+)", str(v))
                return int(m.group(1).replace(",", "")) if m else 0
            def spec(v):
                m = _r2.search(r"\(([\d,]+)\)", str(v))
                if not m: return None
                inner = m.group(1)
                if "%" in str(v) or "." in inner: return None   # 百分比,不是口數
                return int(inner.replace(",", ""))
            for r0 in rows[1:]:
                if len(r0) <= max(ci_b, ci_s): continue
                if "TX" != r0[ci_c].strip() and "臺股期貨" not in r0[ci_c]: continue
                mv = r0[ci_m] if ci_m is not None and len(r0) > ci_m else ""
                if not ("999999" in mv or "所有" in mv or "全部" in mv): continue
                dte = r0[ci_d].strip()
                e = day.setdefault(dte, {})
                net10 = num(r0[ci_b]) - num(r0[ci_s])
                kind = r0[ci_t].strip() if (ci_t is not None and len(r0) > ci_t) else ""
                if "特定" in kind or kind == "1":
                    e["sp"] = net10                                   # 格式A/D:特定法人獨立「列」(D=期交所改用數字代碼 1)
                else:
                    e["b10"] = net10
                    if ci_pb is not None and ci_ps is not None and len(r0) > max(ci_pb, ci_ps):
                        e["sp"] = num(r0[ci_pb]) - num(r0[ci_ps])     # 格式B:特定法人獨立「欄」
                    else:
                        sb, ss = spec(r0[ci_b]), spec(r0[ci_s])
                        if sb is not None and ss is not None and e.get("sp") is None:
                            e["sp"] = sb - ss                          # 格式C:括號含口數(舊)
            ok2 += 1
        except Exception:
            pass
        time.sleep(0.4)
    print(f"  [info] 傳統端點回填:法人 {ok1}/{len(dates)} 日、大額 {ok2}/{len(dates2)} 日")
    return day

def fetch_dividends(stocks):
    """年度股利分派(現金+配股)+ 以現價回算殖利率。來源:證交所/櫃買 openapi(免費)。
       寫入 s["dv"] = {"c":現金股利, "s":配股, "y":現金殖利率%}。"""
    by_id = {s["id"]: s for s in stocks if s.get("market") == "TW"}
    got = 0
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap45_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap45_O"):
        try:
            arr = get_json(url, timeout=60)
            if not (isinstance(arr, list) and arr): raise ValueError("空回應")
            keys = list(arr[0].keys())
            def pk(*pats):
                for k in keys:
                    if all(p in k for p in pats): return k
                return None
            k_id = pk("公司代號") or pk("代號")
            k_c1 = pk("盈餘分配", "現金股利")
            k_c2 = pk("法定盈餘公積", "現金")            # 公積配息
            k_s1 = pk("盈餘轉增資", "股")
            if not (k_id and k_c1):
                print(f"  [debug] 股利欄位:{keys[:10]}"); continue
            k_per = pk("股利所屬")                          # r1137:依「股利所屬年(季)度」去重:季配取最近 4 季、半年配取最近 2 期、年配只取最近一個年度(原本把表內所有列全加,年配會算到兩年)
            rows_by = {}
            for r in arr:
                sid = str(r.get(k_id, "")).strip()
                if sid not in by_id: continue
                c0 = (numf(r.get(k_c1)) or 0) + ((numf(r.get(k_c2)) or 0) if k_c2 else 0)
                s0 = (numf(r.get(k_s1)) or 0) if k_s1 else 0
                if c0 <= 0 and s0 <= 0: continue
                per = str(r.get(k_per, "")).strip() if k_per else ""
                rows_by.setdefault(sid, {})[per or f"_{len(rows_by.get(sid, {}))}"] = [c0, s0]   # 同期重複(更正決議)以後者為準
            agg = {}; est = set()
            for sid, pm in rows_by.items():
                ks = sorted(pm); need = 1
                if any("季" in k for k in ks): take = [k for k in ks if "季" in k][-4:]; need = 4
                elif any("半年" in k for k in ks): take = [k for k in ks if "半年" in k][-2:]; need = 2
                elif ks and all(k.startswith("_") for k in ks): take = ks
                else: take = ks[-1:]
                a0 = agg.setdefault(sid, [0.0, 0.0])
                for k in take: a0[0] += pm[k][0]; a0[1] += pm[k][1]
                if need > len(take) and len(take) >= 2:        # 表內只剩部分期數(季配/半年配)→ 年化,並標 est
                    a0[0] *= need / len(take); a0[1] *= need / len(take); est.add(sid)
                elif need > len(take) and take:                # r1181:只有 1 期不年化(特別股利、改配息頻率時 ×4/×2 會放大成好幾倍:亞泥 23.9%、麗豐 35.4%、南寶 20.1%)
                    est.add(sid)
            for sid, (c0, s0) in agg.items():
                st = by_id[sid]
                dv = {"c": round(c0, 2)}
                if sid in est: dv["est"] = 1                    # 以最近期數年化的推估值
                if s0 > 0: dv["s"] = round(s0, 2)
                px = st.get("price")
                if px and px > 0 and c0 > 0:
                    dv["y"] = round(c0 / px * 100, 2)
                    if dv["y"] > 15 and sid in est: dv["chk"] = 1   # r1181:推估殖利率 >15% 多半是特別股利,前端不拿來當條件
                st["dv"] = dv
                got += 1
            _diag("股利分派openapi", url, 200, len(agg))
        except Exception as e:
            print(f"  [warn] 股利分派: {e}")
            _diag("股利分派openapi", url, -1, 0, e)
    print(f"  股利分派:{got} 檔")

def fetch_pledge(stocks):
    """董監事持股餘額明細(每月)→ 逐公司加總持股與設質,算質押比%。
       來源:證交所/櫃買 openapi(t187ap11 系列);欄位名以模糊比對,抓不到就明講並記診斷。
       寫入 s["plg"] = 質押比(0~100)。>50% 是經典地雷,進財務掃雷。"""
    by_id = {s["id"]: s for s in stocks if s.get("market") == "TW"}
    total = 0
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap11_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O"):
        try:
            arr = get_json(url, timeout=60)
            if not (isinstance(arr, list) and arr): raise ValueError("空回應")
            keys = list(arr[0].keys())
            def pk(*pats):
                for k in keys:
                    if all(p in k for p in pats): return k
                return None
            k_id = pk("公司代號") or pk("代號")
            k_h  = pk("目前持股") or pk("持股數") or pk("選任時持股")
            k_p  = pk("設質") or pk("質押")
            if not (k_id and k_h and k_p):
                print(f"  [debug] 董監質押欄位:{keys[:10]}")
                _diag("董監質押openapi", url, 200, 0, "欄位不符:" + ",".join(keys[:8]))
                continue
            agg = {}
            for r in arr:
                sid = str(r.get(k_id, "")).strip()
                if sid not in by_id: continue
                h0, p0 = numf(r.get(k_h)), numf(r.get(k_p))
                if h0 is None: continue
                a0 = agg.setdefault(sid, [0.0, 0.0])
                a0[0] += h0
                a0[1] += (p0 or 0)
            got = 0
            for sid, (h0, p0) in agg.items():
                if h0 > 0:
                    by_id[sid]["plg"] = round(min(p0 / h0 * 100, 100), 1)
                    got += 1
            total += got
            _diag("董監質押openapi", url, 200, got)
        except Exception as e:
            print(f"  [warn] 董監質押: {e}")
            _diag("董監質押openapi", url, -1, 0, e)
    print(f"  董監質押比:{total} 檔")

def fetch_credit_stocks(stocks):
    """個股融資融券餘額(MI_MARGN,上市)+融券借券賣出餘額(TWT93U)。單位:張。"""
    by_id = {s["id"]: s for s in stocks if s.get("market") == "TW"}
    def pick(keys, *pats):
        for k in keys:
            if all(p.lower() in k.lower() for p in pats): return k
        return None
    n1 = 0
    try:
        arr = get_json("https://openapi.twse.com.tw/v1/exchangeReport/MI_MARGN", timeout=60)
        keys = list(arr[0].keys())
        kc = pick(keys, "Code") or pick(keys, "代號")
        kft = pick(keys, "MarginBalanceOfTheDay") or pick(keys, "融資", "今日餘額")
        kfp = pick(keys, "MarginBalanceOfPreviousDay") or pick(keys, "融資", "前日餘額")
        kst = pick(keys, "ShortBalanceOfTheDay") or pick(keys, "融券", "今日餘額")
        ksp = pick(keys, "ShortBalanceOfPreviousDay") or pick(keys, "融券", "前日餘額")
        if not all((kc, kft, kfp)):
            print(f"  [debug] MI_MARGN 欄位:{keys[:12]}")
        else:
            for r in arr:
                s = by_id.get(str(r.get(kc, "")).strip())
                if not s: continue
                def iv(k):
                    try: return int(float(str(r.get(k, "0")).replace(",", "")))
                    except Exception: return None
                ft, fp = iv(kft), iv(kfp)
                st_, sp = (iv(kst), iv(ksp)) if kst and ksp else (None, None)
                if ft is None: continue
                mg = s.setdefault("mg", {})
                mg["f"] = ft
                if fp is not None: mg["fd"] = ft - fp
                if st_ is not None:
                    mg["s"] = st_
                    if sp is not None: mg["sd"] = st_ - sp
                n1 += 1
    except Exception as e:
        print(f"  [warn] 融資融券(MI_MARGN): {e}")
    n2 = 0
    try:
        arr = None
        d0 = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        for back in range(6):
            qd = (d0 - dt.timedelta(days=back))
            if qd.weekday() >= 5: continue
            u = f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={qd.strftime('%Y%m%d')}&response=json"
            try:
                j = get_json(u, timeout=30)
                if isinstance(j, dict) and j.get("stat") == "OK" and j.get("data"):
                    flds = j.get("fields") or []
                    arr = [dict(zip(flds, row)) for row in j["data"]]
                    print(f"  借券賣出資料日:{qd.strftime('%Y/%m/%d')}")
                    globals()["_SB_DAY"] = qd.strftime("%Y-%m-%d")      # r1128:記下借券資料是哪一天,append_credit 只收同一天的
                    break
            except Exception:
                continue
        if not arr:
            try:   # 官方備援出口:OpenAPI(同一份融券借券資料,最新交易日)
                oa = get_json("https://openapi.twse.com.tw/v1/exchangeReport/TWT93U", timeout=40)
                if isinstance(oa, list) and oa:
                    arr = oa
                    print("  借券賣出資料日:OpenAPI 最新日")
            except Exception:
                pass
        if not arr:
            raise RuntimeError("rwd TWT93U 無資料")
        keys = list(arr[0].keys())
        kc = pick(keys, "Code") or pick(keys, "代號")
        klt = pick(keys, "借券", "當日餘額") or pick(keys, "借券", "今日餘額") or pick(keys, "SBL", "TheDay") or pick(keys, "Lending", "TheDay")
        klp = pick(keys, "借券", "前日餘額") or pick(keys, "SBL", "Previous") or pick(keys, "Lending", "Previous")
        if not klt:
            print(f"  [debug] TWT93U 欄位:{keys[:14]}")
        if not all((kc, klt)):
            print(f"  [debug] TWT93U 欄位:{keys[:12]}")
        else:
            for r in arr:
                s = by_id.get(str(r.get(kc, "")).strip())
                if not s: continue
                def iv(k):
                    try: return int(float(str(r.get(k, "0")).replace(",", "")))
                    except Exception: return None
                lt = iv(klt)
                if lt is None: continue
                lt = round(lt / 1000)                       # 股 → 張
                mg = s.setdefault("mg", {})
                mg["l"] = lt
                lp = iv(klp) if klp else None
                if lp is not None: mg["ld"] = lt - round(lp / 1000)
                n2 += 1
    except Exception as e:
        print(f"  [warn] 借券賣出(TWT93U): {e}")
    # ── FinMind 備援:上櫃融資融券(MI_MARGN 僅涵蓋上市)+ 借券賣出(TWT93U 常封鎖海外IP)──
    miss_mg = [sid for sid, s in by_id.items() if (s.get("mg") or {}).get("f") is None]
    if miss_mg or n2 == 0:
        def _fm(dataset, day):
            params = {"dataset": dataset, "start_date": day, "end_date": day}
            tok = os.environ.get("FINMIND_TOKEN", "")
            if tok: params["token"] = tok
            j = get_json("https://api.finmindtrade.com/api/v4/data", params=params, timeout=60)
            return (j.get("data") or []) if isinstance(j, dict) else []
        days, d = [], dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        while len(days) < 4:
            if d.weekday() < 5: days.append(d.strftime("%Y-%m-%d"))
            d -= dt.timedelta(days=1)
        n3 = 0
        try:
            for day in days:                       # 由近往回找最近有資料的交易日
                rows = _fm("TaiwanStockMarginPurchaseShortSale", day)
                if not rows: continue
                for r in rows:
                    s = by_id.get(str(r.get("stock_id", "")).strip())
                    if not s: continue
                    mg = s.setdefault("mg", {})
                    if mg.get("f") is not None: continue   # 官方已有就不覆蓋
                    ft, fp = numf(r.get("MarginPurchaseTodayBalance")), numf(r.get("MarginPurchaseYesterdayBalance"))
                    st_, sp = numf(r.get("ShortSaleTodayBalance")), numf(r.get("ShortSaleYesterdayBalance"))
                    if ft is None: continue
                    mg["f"] = int(ft); n3 += 1
                    if fp is not None: mg["fd"] = int(ft - fp)
                    if st_ is not None:
                        mg["s"] = int(st_)
                        if sp is not None: mg["sd"] = int(st_ - sp)
                break
        except Exception as e:
            print(f"  [warn] FinMind 融資融券備援: {e}")
        n4 = 0
        try:
            if n2 == 0:
                for day in days:
                    rows = _fm("TaiwanDailyShortSaleBalances", day)
                    if not rows: continue
                    for r in rows:
                        s = by_id.get(str(r.get("stock_id", "")).strip())
                        if not s: continue
                        lt = numf(r.get("SBLShortSalesCurrentDayBalance"))
                        if lt is None: continue
                        mg = s.setdefault("mg", {})
                        mg["l"] = round(lt / 1000)          # 股 → 張
                        lp = numf(r.get("SBLShortSalesPreviousDayBalance"))
                        if lp is not None: mg["ld"] = round(lt / 1000) - round(lp / 1000)
                        n4 += 1
                    break
        except Exception as e:
            print(f"  [warn] FinMind 借券備援: {e}")
        if n3 or n4:
            print(f"  FinMind 備援補入:融資融券 {n3} 檔、借券賣出 {n4} 檔")
    print(f"  信用交易:融資融券 {n1} 檔、借券賣出 {n2} 檔")

def _credit_day(stocks):
    """r1128:openapi MI_MARGN 沒有日期欄,而且它隔天早上才換成前一天的餘額 → 以前一律標成 TODAY,整條融資序列晚一個交易日、
       假日還會多一列。改用 margin.json(fetch_margin.py 按日期抓的)的逐日歷史反查:拿幾檔大股的今日餘額去比對是哪一天的值。"""
    try:
        H = (json.load(open("margin.json", encoding="utf-8")).get("hist") or {})
    except Exception:
        return None
    votes = {}
    by_id = {s["id"]: s for s in stocks if s.get("market") == "TW"}
    for sid in ("2330", "2317", "2303", "2881", "2882", "2454", "2603", "0050", "2308", "3034", "2609", "2002"):
        f = ((by_id.get(sid) or {}).get("mg") or {}).get("f")
        if f is None: continue
        for d0, v in (H.get(sid) or [])[-8:]:
            if v == f: votes[d0] = votes.get(d0, 0) + 1
    if not votes: return None
    day = max(votes, key=lambda d0: (votes[d0], d0))
    return day if votes[day] >= 3 else None

def append_credit(chips, stocks):
    """信用交易逐日累積:cd=日期 / mf=融資餘額 / mv=融券餘額 / sb=借券賣出餘額(張)。
    保留 CRED_DAYS 個交易日;同日重跑覆蓋。作為前端 FinMind 直連失敗時的站內回退。"""
    if TODAY.weekday() >= 5:   # 週末排程跑到的是週五資料,避免重複附加
        return
    day = _credit_day(stocks)
    if not day:
        print("  [warn] 信用交易:對不出 openapi 餘額是哪一天的(margin.json 沒有或對不上),本輪不附加"); return
    try:
        _HOL = set((json.load(open("holidays.json", encoding="utf-8")).get("tw") or {}).keys())
        if day in _HOL: print(f"  信用交易:{day} 是休市日,不附加"); return
    except Exception: pass
    print(f"  信用交易:餘額日期 {day}(由 margin.json 反查)")
    for s in stocks:
        if s.get("market") == "TW" and s.get("mg"): s["mg"]["d"] = day      # r1128:前端標示餘額是哪一天的
    for s in stocks:
        if s.get("market") != "TW": continue
        mg = s.get("mg") or {}
        if mg.get("f") is None and mg.get("l") is None: continue
        e = chips.setdefault(s["id"], {})
        cd = e.setdefault("cd", []); mf = e.setdefault("mf", [])
        mv = e.setdefault("mv", []); sb = e.setdefault("sb", [])
        for a in (mf, mv, sb):
            while len(a) < len(cd): a.append(None)
        lv = mg.get("l") if globals().get("_SB_DAY") in (None, day) else None   # 借券日期跟融資日期不同(晚上借券先出)→ 等隔天再記
        if cd and cd[-1] == day:
            mf[-1], mv[-1] = mg.get("f"), mg.get("s")
            if lv is not None: sb[-1] = lv
        else:
            cd.append(day); mf.append(mg.get("f")); mv.append(mg.get("s")); sb.append(lv)
        if len(cd) > CRED_DAYS:
            e["cd"], e["mf"], e["mv"], e["sb"] = cd[-CRED_DAYS:], mf[-CRED_DAYS:], mv[-CRED_DAYS:], sb[-CRED_DAYS:]

def fetch_credit_macro(prev, stocks=None):
    """大盤信用交易:上市融資餘額(億)+融券(萬張,FinMind 90日歷史);
    上櫃合計由站內個股快照逐日累積(FinMind 無櫃買總表)。"""
    out = None
    try:
        start = (dt.datetime.now() - dt.timedelta(days=95)).strftime("%Y-%m-%d")
        j = get_json("https://api.finmindtrade.com/api/v4/data"
                     f"?dataset=TaiwanStockTotalMarginPurchaseShortSale&start_date={start}",
                     timeout=40)
        rows = j.get("data") if isinstance(j, dict) else (j if isinstance(j, list) else [])
        hist, hist_sv = {}, {}
        for r in rows or []:
            nm, d0 = str(r.get("name", "")), str(r.get("date", ""))
            try: bal = float(r.get("TodayBalance", r.get("balance", 0)))
            except Exception: continue
            if "MarginPurchaseMoney" in nm: hist[d0] = round(bal / 1e8, 1)      # 融資金額 元→億
            elif nm.startswith("ShortSale") and "Money" not in nm:   hist_sv[d0] = round(bal / 1e4, 1)   # 融券張數 張→萬張(r1128:FinMind 的名稱是 ShortSale,原本比對 ShortSaleVolume 永遠對不到)
        if hist:
            ds = sorted(hist)[-60:]
            h = {"d": ds, "fin": [hist[d] for d in ds],
                 "sv": [hist_sv.get(d) for d in ds]}
            last, p = h["fin"][-1], (h["fin"][-2] if len(ds) > 1 else None)
            out = {"d": ds[-1], "fin": last,
                   "finD": round(last - p, 1) if p is not None else None,
                   "sv": h["sv"][-1], "h": h}
            print(f"  大盤融資餘額:{last} 億 / 融券 {h['sv'][-1]} 萬張(歷史 {len(ds)} 日)")
    except Exception as e:
        print(f"  [warn] 大盤融資: {e}")
    if out is None:
        out = dict(prev) if prev else None
    # ── 上櫃合計:加總站內 OTC 個股融資/融券張數,逐日累積 ──
    try:
        if stocks and out is not None and TODAY.weekday() < 5:
            fsum = ssum = 0; n = 0
            for s in stocks:
                if s.get("ex") != "otc": continue
                mg = s.get("mg") or {}
                if mg.get("f") is not None: fsum += mg["f"]; n += 1
                if mg.get("s") is not None: ssum += mg["s"]
            if n > 200:   # 覆蓋夠多檔才可信
                otc = dict((prev or {}).get("otc") or {})
                od, of, os_ = list(otc.get("d") or []), list(otc.get("f") or []), list(otc.get("s") or [])
                day = _credit_day(stocks) or TODAY.isoformat()      # r1128:用餘額真正的日期(上市反查),不是跑的那天
                if od and od[-1] == day: of[-1], os_[-1] = fsum, ssum
                else: od.append(day); of.append(fsum); os_.append(ssum)
                out["otc"] = {"d": od[-130:], "f": of[-130:], "s": os_[-130:]}
                out["otcF"], out["otcS"] = fsum, ssum
                print(f"  上櫃信用合計:融資 {fsum:,} 張 / 融券 {ssum:,} 張({n} 檔)")
            elif (prev or {}).get("otc"):
                out["otc"] = prev["otc"]
                out["otcF"], out["otcS"] = prev.get("otcF"), prev.get("otcS")
        elif (prev or {}).get("otc") and out is not None:
            out["otc"] = prev["otc"]; out["otcF"], out["otcS"] = prev.get("otcF"), prev.get("otcS")
    except Exception as e:
        print(f"  [warn] 上櫃信用合計: {e}")
    return out

def fetch_pe_bulk():
    """全市場本益比/股價淨值比:證交所 BWIBBU_ALL(上市)+ 櫃買 OpenAPI(上櫃)。"""
    out = {}
    def grab(url, tag):
        try:
            arr = get_json(url, timeout=40)
            if not isinstance(arr, list) or not arr: return
            keys = list(arr[0].keys())
            k = lambda *ns: next((x for x in keys if all(n.lower() in x.lower() for n in ns)), None)
            kid = k("code") or k("securitiescompanycode") or k("stock")
            kpe = k("peratio") or k("priceearning")
            kpb = k("pbratio") or k("pricebook")
            if not kid or not kpe:
                print(f"  [warn] 本益比({tag})欄位不符: {keys[:6]}"); return
            n0 = len(out)
            for r in arr:
                sid = str(r.get(kid, "")).strip()
                pe = numf(r.get(kpe)); pb = numf(r.get(kpb)) if kpb else None
                if sid and pe and 0 < pe < 5000:
                    out[sid] = (pe, pb)
            print(f"  本益比({tag}):+{len(out)-n0} 檔")
        except Exception as e:
            print(f"  [warn] 本益比({tag}): {e}")
    grab("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL", "上市")
    grab("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis", "上櫃")
    # 第三來源備援:官方端點失效/欄位變動時,FinMind PER 以日期查全市場
    if len(out) < 800:
        try:
            d0 = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
            for _ in range(4):
                if d0.weekday() < 5:
                    day = d0.strftime("%Y-%m-%d")
                    params = {"dataset": "TaiwanStockPER", "start_date": day, "end_date": day}
                    tok = os.environ.get("FINMIND_TOKEN", "")
                    if tok: params["token"] = tok
                    j = get_json("https://api.finmindtrade.com/api/v4/data", params=params, timeout=60)
                    rows = j.get("data") if isinstance(j, dict) else None
                    n0 = len(out)
                    for r in rows or []:
                        sid = str(r.get("stock_id", "")).strip()
                        pe, pb = numf(r.get("PER")), numf(r.get("PBR"))
                        if sid and sid not in out and pe and 0 < pe < 5000:
                            out[sid] = (pe, pb)
                    if len(out) > n0:
                        print(f"  本益比(FinMind 備援 {day}):+{len(out)-n0} 檔"); break
                d0 -= dt.timedelta(days=1)
        except Exception as e:
            print(f"  [warn] 本益比 FinMind 備援: {e}")
    return out

def fetch_taifex(prev_fut=None):
    """台指期籌碼:三大法人/十大交易人/散戶小台,含 60 日歷史(供詳細頁畫圖)。"""
    day = {}   # date -> {fx,it,dl,rt,b10,sp}
    try:
        arr = get_json("https://openapi.taifex.com.tw/v1/MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsByDate", timeout=60)
        keys = list(arr[0].keys())
        print(f"  [debug] 期貨法人欄位: {keys[:10]}")
        k = lambda *ns: next((x for x in keys if all(n in x for n in ns)), None)
        kd, kp, ki = k("日期") or k("Date"), k("商品名稱") or k("商品") or k("Commodity") or k("Contract"), k("身份別") or k("身分別") or k("Investor") or k("Institut")
        kn = k("多空", "淨額")
        for r in arr:
            d = str(r.get(kd, "")).strip()
            prod, ident = str(r.get(kp, "")), str(r.get(ki, ""))
            try: net = int(float(str(r.get(kn, "0")).replace(",", "")))
            except Exception: continue
            e = day.setdefault(d, {})
            if "臺股期貨" in prod and "小型" not in prod and "微型" not in prod:
                if "外資" in ident: e["fx"] = net
                elif "投信" in ident: e["it"] = net
                elif "自營" in ident: e["dl"] = net
            if "小型臺指" in prod and any(n in ident for n in ("外資", "投信", "自營")):
                e["mtx"] = e.get("mtx", 0) + net
    except Exception as e:
        print(f"  [warn] 期貨法人: {e}")
    try:
        arr = get_json("https://openapi.taifex.com.tw/v1/OpenInterestOfLargeTradersFutures", timeout=60)
        keys = list(arr[0].keys())
        k = lambda *ns: next((x for x in keys if all(n in x for n in ns)), None)
        kd = k("日期"); kp = k("契約") or k("商品"); km = k("月份") or k("週別")
        kb10 = k("十大", "買方", "部位數") or k("十大", "買方")
        ks10 = k("十大", "賣方", "部位數") or k("十大", "賣方")
        def num(v):
            m = _re.match(r"\s*([\d,]+)", str(v) or "")
            return int(m.group(1).replace(",", "")) if m else 0
        def spec(v):
            m = _re.search(r"\(([\d,]+)\)", str(v) or "")
            return int(m.group(1).replace(",", "")) if m else None
        for r in arr:
            d = str(r.get(kd, "")).strip()
            if "臺股期貨" not in str(r.get(kp, "")) or "小型" in str(r.get(kp, "")): continue
            mv = str(r.get(km, ""))
            if not ("999999" in mv or "所有" in mv or "全部" in mv): continue
            b, s2 = r.get(kb10), r.get(ks10)
            e = day.setdefault(d, {})
            e["b10"] = num(b) - num(s2)
            sb, ss = spec(b), spec(s2)
            if sb is not None and ss is not None: e["sp"] = sb - ss
    except Exception as e:
        print(f"  [warn] 十大交易人: {e}")
    # 備援一:FinMind(法人+小台,90日歷史,一次到位)
    if not any(e.get("fx") is not None for e in day.values()):
        try:
            _finmind_fut(day)
        except Exception as e:
            print(f"  [warn] FinMind: {e}")
    # 備援二:期交所傳統下載端點(主要補十大交易人;法人若仍缺也一併嘗試)
    need_big = not any(e.get("b10") is not None for e in day.values())
    need_inst = not any(e.get("fx") is not None for e in day.values())
    if need_big or need_inst:
        print(f"  [info] 傳統端點補洞(十大:{need_big}/法人:{need_inst})…")
        try:
            fb = _taifex_csv_fallback()
            for dte, e in (fb or {}).items():
                tgt = day.setdefault(dte, {})
                for k, v in e.items():
                    if tgt.get(k) is None:
                        tgt[k] = v
        except Exception as e:
            print(f"  [warn] 傳統端點: {e}")
    if not day:
        print("  台指期籌碼:無資料")
        return None
    # 併入舊歷史,去重排序留 60 日
    hist = {}
    if prev_fut and isinstance(prev_fut.get("h"), dict):
        ph = prev_fut["h"]
        for i, d in enumerate(ph.get("d", [])):
            hist[d] = {kk: (ph.get(kk2) or [None]*len(ph["d"]))[i]
                       for kk, kk2 in [("fx","fx"),("it","it"),("dl","dl"),("rt","rt"),("b10","b10"),("sp","sp")]}
    for d, e in day.items():
        h = hist.setdefault(d, {})
        for kk in ("fx","it","dl","b10","sp"):
            if e.get(kk) is not None: h[kk] = e[kk]
        if e.get("mtx") is not None: h["rt"] = -e["mtx"]
    ds = sorted(hist)[-60:]
    H = {"d": ds}
    for kk in ("fx","it","dl","rt","b10","sp"):
        H[kk] = [hist[d].get(kk) for d in ds]
    last, prev = ds[-1], (ds[-2] if len(ds) > 1 else None)
    def pair(kk):
        v = hist[last].get(kk)
        if v is None: return None
        pv = hist[prev].get(kk) if prev else None
        return [v, (v - pv) if pv is not None else None]
    fut = {"d": last, "h": H,
           "inst": [[nm, *(pair(kk) or [None, None])] for nm, kk in
                    [("外資","fx"),("投信","it"),("自營商","dl")] if pair(kk)],
           "big": ([hist[last].get("b10"), hist[last].get("sp")]
                   if hist[last].get("b10") is not None else None),
           "ret": pair("rt")}
    print(f"  台指期籌碼:{last}(歷史 {len(ds)} 日/法人 {len(fut['inst'])} 項/十大 {'有' if fut['big'] else '無'})")
    return fut

def _act_delta(prev_hold, hold, etf_chg, chg_map, today_iso, px_map=None):
    """主動式ETF調倉估算:今日權重 − 昨日權重×(1+成分股日漲幅)/(1+ETF日漲幅)。
    正值≈主動加碼(百分點),已扣除價格漲跌造成的被動權重變化;觀測範圍=前十大。"""
    try:
        pt = {r[0]: (r[1], r[2]) for r in (prev_hold or {}).get("top") or [] if r[2] is not None}
        nt = {r[0]: (r[1], r[2]) for r in (hold or {}).get("top") or [] if r[2] is not None}
        if not pt or not nt: return None
        if (prev_hold or {}).get("d") == today_iso: return None      # 同日重跑不算
        re_ = (etf_chg or 0) / 100.0
        aum1 = (hold or {}).get("aum")
        aum0 = (prev_hold or {}).get("aum") or aum1
        mv = []
        for sym, (nm, w1) in nt.items():
            if sym not in pt: continue
            w0 = pt[sym][1]
            rs = (chg_map.get(sym) or 0) / 100.0
            passive = w0 * (1 + rs) / (1 + re_) if (1 + re_) != 0 else w0
            adj = round(w1 - passive, 2)
            if abs(adj) < 0.15: continue
            row_ = [sym, nm, w1, adj]
            p1 = (px_map or {}).get(sym)
            if p1 and aum1 and aum0 and (1 + rs) != 0:      # 估算張數/金額:權重×規模÷股價
                p0 = p1 / (1 + rs)
                sh1 = w1 / 100 * aum1 / p1 / 1000
                sh0 = w0 / 100 * aum0 / p0 / 1000
                dsh = int(round(sh1 - sh0))
                damt = round(dsh * p1 * 1000 / 1e8, 2)
                row_ += [dsh, damt]
            mv.append(row_)
        mv.sort(key=lambda x: -abs(x[5]) if len(x) > 5 else -abs(x[3]))
        ins  = [[s2, nt[s2][0], nt[s2][1]] for s2 in nt if s2 not in pt][:3]
        outs = [[s2, pt[s2][0]] for s2 in pt if s2 not in nt][:3]
        if not mv and not ins and not outs: return None
        return {"d": today_iso, "mv": mv[:6], "in": ins, "out": outs}
    except Exception:
        return None

def fetch_etf_holdings(stocks):
    """主動式 ETF 持股:讀 etf_hold.json(由 fetch_etf.py 從 MoneyDJ 抓),
    填入 s["hold"]["top"] 並用 _act_delta 算每日調倉(s["act"])。零 Yahoo。"""
    try:
        with open("etf_hold.json", encoding="utf-8") as f:
            eh = json.load(f).get("h", {})
    except Exception as e:
        print(f"  ETF 持股:無 etf_hold.json,略過({e})"); return
    if not eh:
        print("  ETF 持股:etf_hold.json 空,略過"); return
    by_id = {s["id"]: s for s in stocks}
    rev = {}                                   # r751:反查索引 個股 → 持有它的主動式 ETF
    chg_map = {s["id"]: s.get("chg") for s in stocks if s.get("chg") is not None}
    px_map = {s["id"]: s.get("price") for s in stocks if s.get("price")}
    n_hold = n_act = 0
    for eid, hh in eh.items():
        s = by_id.get(eid)
        if not s or not hh.get("top"): continue
        top = hh["top"]                                    # [[代號,名稱,權重%,股數],...]
        prev_hold = dict(s.get("hold") or {})              # 昨日持股(算調倉用)
        # 寫入今日持股(對齊既有格式:top=[代號,名稱,權重];股數存 sh 供調倉估算)
        s.setdefault("hold", {})
        s["hold"]["top"] = [[r[0], r[1], r[2]] for r in top]
        s["hold"]["d"] = hh.get("d")
        s["hold"]["sh"] = {r[0]: r[3] for r in top if len(r) > 3}   # 代號→股數
        if hh.get("aum"): s["hold"]["aum"] = hh["aum"]              # r748:規模(舊版一直是 None,張數/市值算不出來)
        n_hold += 1
        # ── r751:個股反查——哪些主動式 ETF 持有我、今天加減碼多少 ──
        # MoneyDJ 現在有真實股數,增減直接相減即可,不必再用「權重×規模÷股價」推估。
        try:
            aum = hh.get("aum")
            pv = {r[0]: r[2] for r in (prev_hold.get("top") or [])}       # 昨日權重
            psh = prev_hold.get("sh") or {}                               # 昨日股數
            fresh = bool(pv) and prev_hold.get("d") != hh.get("d")        # 資料日沒換 → 不算增減
            lots = lambda x: int(round(x / 1000)) if x else None
            cur = set()
            for r in top:
                sym, w1 = r[0], r[2]
                if len(r) > 4 and r[4] == "f": continue                   # 期貨部位不進個股反查
                cur.add(sym)
                sh1 = r[3] if len(r) > 3 else None
                dw = dsh = None; kind = "hold"
                if fresh:
                    if sym in pv:
                        dw = round(w1 - pv[sym], 2)
                        if sh1 is not None and psh.get(sym) is not None: dsh = lots(sh1 - psh[sym])
                    else:
                        kind = "new"; dw = w1; dsh = lots(sh1)
                mv = round(w1 / 100 * aum / 1e8, 2) if aum else None
                rev.setdefault(sym, []).append([eid, s["name"], w1, lots(sh1), dw, dsh, mv, kind, hh.get("d")])
            if fresh:
                for sym in pv:                                            # 昨天有、今天沒有 → 出清
                    if sym in cur: continue
                    rev.setdefault(sym, []).append([eid, s["name"], 0, 0, round(-pv[sym], 2),
                                                   (-lots(psh[sym]) if psh.get(sym) else None), 0, "out", hh.get("d")])
        except Exception:
            pass
        # 調倉估算:今日 vs 昨日(需昨日有 top)
        try:
            if prev_hold.get("top"):
                delta = _act_delta(prev_hold, s["hold"], s.get("chg"),
                                   chg_map, TODAY.isoformat(), px_map)
                if delta:
                    s["act"] = delta; n_act += 1
        except Exception:
            pass
    n_rev = 0
    for sym, arr in rev.items():
        st = by_id.get(sym)
        if not st: continue
        arr.sort(key=lambda x: -(x[6] or 0))                              # 依市值大→小
        st["aetf"] = arr[:12]
        n_rev += 1
    print(f"  ETF 持股:更新 {n_hold} 檔(主動式調倉估算 {n_act} 檔;個股反查 {n_rev} 檔)")

def build_tdcc_trend(stocks):
    """集保股權分散 v2:每股每週存 9 組級距(可前端換算任意大戶/散戶門檻)。
    g=[L15,L14,L13,L12,L11,L10,L9,L8,L1-7](% 各級距佔比;官方 15 級,張=千股)"""
    import csv, io
    try:
        with open("tdcc.json", encoding="utf-8") as fp:
            J = json.load(fp)
        if J.get("v") != 2: J = {"v": 2, "d": [], "s": {}}
    except Exception:
        J = {"v": 2, "d": [], "s": {}}
    try:
        r = requests.get("https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=90)
        r.raise_for_status()
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    except Exception as e:
        print(f"  [warn] TDCC opendata: {e}")
        return
    if len(rows) < 10: return
    hdr = rows[0]; ci = {}
    for i2, name in enumerate(hdr):
        n = str(name)
        if "日期" in n: ci["d"] = i2
        elif "代號" in n: ci["sid"] = i2
        elif "分級" in n: ci["lv"] = i2
        elif "比例" in n: ci["pct"] = i2
    if len(ci) < 4:
        print(f"  [diag] TDCC 欄位: {hdr}"); return
    GIDX = {15:0, 14:1, 13:2, 12:3, 11:4, 10:5, 9:6, 8:7}   # 其餘 1~7 → 8
    agg = {}; date = None
    for r2 in rows[1:]:
        try:
            d0 = str(r2[ci["d"]]).strip()
            date = date or (f"{d0[:4]}-{d0[4:6]}-{d0[6:8]}" if len(d0) == 8 else d0)
            sid = str(r2[ci["sid"]]).strip()
            lv = int(str(r2[ci["lv"]]).strip())
            pct = float(str(r2[ci["pct"]]).replace(",", ""))
        except Exception:
            continue
        if not (1 <= lv <= 15): continue
        g = agg.setdefault(sid, [0.0]*9)
        g[GIDX.get(lv, 8)] += pct
    if not date or not agg: return
    if date in J["d"]:
        print(f"  TDCC 週資料 {date} 已存在,略過"); return
    J["d"].append(date)
    if len(J["d"]) > 26:
        cut = len(J["d"]) - 26; J["d"] = J["d"][cut:]
        for sid in J["s"]: J["s"][sid] = J["s"][sid][cut:]
    n_pad = len(J["d"]) - 1
    ids = {s["id"] for s in stocks if s.get("market") == "TW" and not s.get("etf")}
    for sid, g in agg.items():
        if sid not in ids: continue
        arr = J["s"].setdefault(sid, [None]*n_pad)
        while len(arr) < n_pad: arr.append(None)
        arr.append([round(x, 2) for x in g])
    for sid in list(J["s"].keys()):
        while len(J["s"][sid]) < len(J["d"]): J["s"][sid].append(None)
    with open("tdcc.json", "w", encoding="utf-8") as fp:
        json.dump(J, fp, ensure_ascii=False, separators=(",", ":"))
    print(f"  TDCC 週資料:{date} 新增,{len(J['d'])} 週 × {len(J['s'])} 檔")

def build_fut_table():
    """期貨籌碼先行指標表(近14個交易日):現貨成交值/三大法人現貨/外資期貨淨OI/
    選擇權PCR/外資選擇權淨OI/小台散戶多空比(韭菜指數)/大台總OI。
    來源:FinMind(歷史回補)+ 期交所 openapi(PCR)。全部每日盤後資料。"""
    tok = os.environ.get("FINMIND_TOKEN", "")
    start = (TODAY - dt.timedelta(days=30)).isoformat()

    def _fm(dataset, data_id=None):
        params = {"dataset": dataset, "start_date": start}
        if data_id: params["data_id"] = data_id
        if tok: params["token"] = tok
        j = get_json("https://api.finmindtrade.com/api/v4/data", params=params, timeout=60)
        return (j.get("data") or []) if isinstance(j, dict) else []

    T = {}
    def nrm(d2):
        d2 = str(d2 or "").strip().replace("/", "-")
        dg = d2.replace("-", "")
        if len(dg) == 8 and dg.isdigit(): return f"{dg[:4]}-{dg[4:6]}-{dg[6:8]}"
        if len(dg) == 7 and dg.isdigit(): return f"{int(dg[:3])+1911}-{dg[3:5]}-{dg[5:7]}"
        return d2
    def row(d2): return T.setdefault(nrm(d2), {"d": nrm(d2)})
    try:                                   # 繼承昨日表(讓僅有「當日源」的欄位可跨日累積)
        with open("data.json", encoding="utf-8") as fp:
            _old = (json.load(fp).get("macro", {}).get("futtab") or [])
        for r0 in _old:
            if r0.get("d"): T[r0["d"]] = dict(r0)
        print(f"  futtab 繼承昨表:{len(_old)} 列")
    except Exception as e:
        print(f"  [warn] futtab 繼承失敗(將全新重建): {e}")
    # r1241:永久紀錄 archive/futtab_hist.json。12/16 發現 data.json 在這一步之前有時已被改寫、沒有 futtab(log「繼承昨表:0 列」),
    #   期交所 CSV 備援那天又沒回 → 前五大/前十大留倉等「只有當日源」的欄位整段消失。改成每次都先從永久紀錄補,欄位只補不刪。
    _FH = "archive/futtab_hist.json"
    try:
        with open(_FH, encoding="utf-8") as fp: _hist = json.load(fp)
        _n0 = 0
        for d0, r0 in _hist.items():
            if d0 < (TODAY - dt.timedelta(days=40)).isoformat(): continue
            cur = T.setdefault(d0, {"d": d0})
            for k0, v0 in r0.items():
                if cur.get(k0) is None and v0 is not None: cur[k0] = v0; _n0 += 1
        print(f"  futtab 永久紀錄補回:{_n0} 格")
    except FileNotFoundError: _hist = {}
    except Exception as e:
        _hist = {}; print(f"  [warn] futtab 永久紀錄讀取: {e}")

    # 1. 現貨成交值(TWSE FMTQIK,自帶當月歷史)
    try:
        arr = get_json("https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK", timeout=40) or []
        for r in arr:
            d2 = str(r.get("Date", ""))
            d2 = f"{int(d2[:3])+1911}-{d2[3:5]}-{d2[5:7]}" if len(d2) == 7 and d2.isdigit() else d2.replace("/", "-")
            v = None
            for k in r:
                if "TradeValue" in k or "成交金額" in k: v = r[k]
            try: row(d2)["amt"] = round(float(str(v).replace(",", "")) / 1e8, 1)
            except Exception: pass
        pm = (TODAY.replace(day=1) - dt.timedelta(days=1))
        # rwd 官方檔收盤約 15:00 即含當日;openapi 版可能延遲——當月+上月都抓,以 rwd 為準
        for ym in (f"{TODAY:%Y%m}", pm.strftime("%Y%m")):
            j2 = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={ym}01&response=json", timeout=40)
            if isinstance(j2, dict) and j2.get("data"):
                fields = j2.get("fields") or []
                ai = next((i for i, f2 in enumerate(fields) if "成交金額" in str(f2)), 2)
                for r in j2["data"]:
                    try: row(r[0])["amt"] = round(float(str(r[ai]).replace(",", "")) / 1e8, 1)
                    except Exception: pass
    except Exception as e:
        print(f"  [warn] futtab 成交值: {e}")

    # 2. 三大法人現貨買賣超(億)
    # r1126:原本直接「累加」到繼承來的昨日表上 → 每跑一次全套班,同一天的外資/投信/自營就再加一次
    #       (10/15 外資 −3,025.6 → −6,051.2 → −9,076.8 億,天天在跳)。改成這次抓到的先在新 dict 加總(自營=自行買賣+避險),再整筆覆蓋。
    try:
        acc = {}
        for r in _fm("TaiwanStockTotalInstitutionalInvestors"):
            d2 = r.get("date"); nm = str(r.get("name", ""))
            net = (numf(r.get("buy")) or 0) - (numf(r.get("sell")) or 0)
            key = None
            if ("Foreign" in nm or "外資" in nm) and "Dealer" not in nm and "自營" not in nm: key = "f"
            elif "Trust" in nm or "投信" in nm: key = "t"
            elif "Dealer" in nm or "自營" in nm: key = "dl"
            if d2 and key:
                acc.setdefault(nrm(d2), {}); acc[nrm(d2)][key] = acc[nrm(d2)].get(key, 0) + net
        for d2, m in acc.items():
            for key, v in m.items(): row(d2)[key] = round(v / 1e8, 1)
        print(f"  futtab 法人現貨:{len(acc)} 天(整筆覆蓋)")
    except Exception as e:
        print(f"  [warn] futtab 法人現貨: {e}")

    # 3. 期貨法人淨OI(TX 外資;MTX 三法人合計 → 韭菜)
    def _fut_oi(pid):
        out = {}
        for r in _fm("TaiwanFuturesInstitutionalInvestors", pid):
            d2 = r.get("date"); nm = str(r.get("institutional_investors", ""))
            lo = numf(r.get("long_open_interest_balance_volume")) or 0
            so = numf(r.get("short_open_interest_balance_volume")) or 0
            out.setdefault(d2, {})[nm] = lo - so
        return out
    mtx = {}
    try:
        tx = _fut_oi("TX")
        mtx = _fut_oi("MTX")
        for d2, m in tx.items():
            fk = next((k for k in m if "外資" in k or "Foreign" in k), None)
            if not fk: continue
            # 坊間慣用口徑「外資大小」:大台 + 小台÷4(4口小台=1口大台);與各家籌碼表對得上
            fm = next((v for k, v in (mtx.get(d2) or {}).items()
                       if "外資" in k or "Foreign" in k), 0)
            row(d2)["txf"] = int(round(m[fk] + fm / 4))
    except Exception as e:
        print(f"  [warn] futtab 期貨法人: {e}")

    # 4. 總OI + 韭菜指數
    def _tot_oi(pid):
        out = {}
        for r in _fm("TaiwanFuturesDaily", pid):
            if str(r.get("trading_session", "position")) != "position": continue
            d2 = r.get("date"); oi = numf(r.get("open_interest")) or 0
            out[d2] = out.get(d2, 0) + oi
        return out
    try:
        txoi = _tot_oi("TX"); mtxoi = _tot_oi("MTX")
        for d2, v in txoi.items(): row(d2)["oi"] = int(v)
        for d2, tot in mtxoi.items():
            m2 = mtx.get(d2)
            if not m2: continue                      # 法人OI未公布(盤中)不硬算
            inst = sum(m2.values())
            if tot > 0: row(d2)["leek"] = round((-inst) / tot * 100, 2)
    except Exception as e:
        print(f"  [warn] futtab 總OI: {e}")
    # 備援:最新交易日 FinMind 日行情尚未同步 → 期交所 openapi 官方日行情(收盤約15:00即有)
    _lw0 = TODAY
    while _lw0.weekday() >= 5: _lw0 -= dt.timedelta(days=1)
    _lw0 = _lw0.isoformat()
    if _lw0 not in T or T[_lw0].get("oi") is None or T[_lw0].get("leek") is None:
        try:
            arr = get_json("https://openapi.taifex.com.tw/v1/DailyMarketReportFut", timeout=40) or []
            tx_oi = mtx_oi = 0.0
            kd = kc = ko = None
            for r0 in arr:
                if kd is None:
                    ks = list(r0.keys())
                    kd = next((k for k in ks if "日期" in k or "Date" in k), None)
                    kc = next((k for k in ks if "契約" in k or "Contract" in k), None)
                    ko = next((k for k in ks if "未沖銷" in k or "OpenInterest" in k or "未平倉" in k), None)
                    if None in (kc, ko): break
                cid = str(r0.get(kc, "")).strip().upper()
                oi0 = numf(r0.get(ko))
                if oi0 is None: continue
                if cid in ("TX", "臺股期貨"): tx_oi += oi0
                elif cid in ("MTX", "小型臺指", "小型臺指期貨"): mtx_oi += oi0
            d2 = None
            if arr and kd:
                dd = str(arr[0].get(kd, "")).replace("/", "-").strip()
                if len(dd) == 8 and dd.isdigit(): dd = f"{dd[:4]}-{dd[4:6]}-{dd[6:8]}"
                d2 = dd if len(dd) == 10 else _lw0
            else:
                d2 = _lw0
            if tx_oi > 0 and (d2 not in T or T[d2].get("oi") is None):
                row(d2)["oi"] = int(tx_oi)
            if mtx_oi > 0 and (d2 not in T or T[d2].get("leek") is None):
                m2 = mtx.get(d2)
                if m2:
                    inst = sum(m2.values())
                    row(d2)["leek"] = round((-inst) / mtx_oi * 100, 2)
            print(f"  futtab 總OI 官方備援:{d2} 大台{int(tx_oi):,} 小台{int(mtx_oi):,}")
        except Exception as e:
            print(f"  [warn] futtab 總OI 官方備援: {e}")

    # 5. 選擇權外資淨OI + PCR
    try:
        opt = {}
        for r in _fm("TaiwanOptionInstitutionalInvestors", "TXO"):
            d2 = r.get("date"); nm = str(r.get("institutional_investors", ""))
            if "外資" not in nm and "Foreign" not in nm: continue
            lo = numf(r.get("long_open_interest_balance_amount")) or 0   # 契約金額(千元)
            so = numf(r.get("short_open_interest_balance_amount")) or 0
            cp = str(r.get("call_put") or r.get("type") or "")
            sign = -1 if ("賣" in cp or "put" in cp.lower()) else 1
            # 坊間慣用口徑:外(選)= 買權淨額 −賣權淨額(方向調整後的多空力道,千元)
            opt[d2] = opt.get(d2, 0) + sign * (lo - so)
        for d2, v in opt.items(): row(d2)["txo"] = int(v)
    except Exception as e:
        print(f"  [warn] futtab 選擇權法人: {e}")
    try:
        arr = get_json("https://openapi.taifex.com.tw/v1/PutCallRatio", timeout=40) or []
        gotp = 0
        for r in arr:
            keys = list(r.keys())
            kd = next((k for k in keys if "date" in k.lower() or "日期" in k), None)
            kp = next((k for k in keys if ("ratio" in k.lower() and "oi" in k.lower())), None) or \
                 next((k for k in keys if "未平倉" in k and "比" in k), None) or \
                 next((k for k in keys if "ratio" in k.lower() or "比率" in k), None)
            if not (kd and kp): continue
            try:
                row(r[kd])["pcr"] = round(float(str(r[kp]).replace("%", "").replace(",", "")), 1)
                gotp += 1
            except Exception: pass
        if not gotp and arr:
            print(f"  [diag] PCR 欄位樣本: {list(arr[0].keys())}")
    except Exception as e:
        print(f"  [warn] futtab PCR: {e}")
    # 最新交易日仍缺 PCR → 期交所傳統 CSV 下載端點備援(pcRatioDown)
    def _last_wd():
        d0 = TODAY
        while d0.weekday() >= 5:
            d0 -= dt.timedelta(days=1)
        return d0.isoformat()
    _lw = _last_wd()
    if _lw not in T or T[_lw].get("pcr") is None:
        try:
            import csv as _csv, io as _io
            rr0 = requests.post("https://www.taifex.com.tw/cht/3/pcRatioDown",
                data={"queryStartDate": (TODAY - dt.timedelta(days=20)).strftime("%Y/%m/%d"),
                      "queryEndDate": TODAY.strftime("%Y/%m/%d")},
                headers=UA, timeout=30)
            txt = None
            for enc in ("utf-8-sig", "big5", "cp950", "utf-8"):
                try: txt = rr0.content.decode(enc); break
                except Exception: continue
            rows2 = [r for r in _csv.reader(_io.StringIO(txt or rr0.text))
                     if r and any(c.strip() for c in r)]
            hdr = rows2[0] if rows2 else []
            pi = next((i for i, h in enumerate(hdr) if "未平倉" in h and "比" in h), None)
            di = next((i for i, h in enumerate(hdr) if "日期" in h), 0)
            got2 = 0
            if pi is not None:
                for rr in rows2[1:]:
                    if len(rr) <= pi: continue
                    v = numf(rr[pi])
                    if v is None: continue
                    row(rr[di])["pcr"] = round(v, 1); got2 += 1
            print(f"  futtab PCR CSV 備援:+{got2} 日" if got2
                  else f"  [diag] PCR CSV 表頭: {hdr[:8]}")
        except Exception as e:
            print(f"  [warn] futtab PCR CSV 備援: {e}")

    # 6. 前五大/前十大交易人留倉(臺股期貨全月份・全部交易人)
    def _net_from(r, tag):
        ks = list(r.keys())
        pick = lambda side: next((r[k] for k in ks
            if tag in k.replace("_", "").replace(" ", "").lower() and side in k.lower()), None)
        b = numf(pick("buy")) if pick("buy") is not None else numf(pick("長") or pick("多"))
        s2 = numf(pick("sell")) if pick("sell") is not None else numf(pick("空"))
        return (b - s2) if (b is not None and s2 is not None) else None
    got_lt = 0
    try:                                   # 主源:FinMind(可回補)
        for r in _fm("TaiwanFuturesOpenInterestLargeTraders", "TX"):
            d2 = r.get("date")
            if not d2: continue
            cd = str(r.get("contract_date", r.get("contract", "")))
            nm2 = str(r.get("name", "")) + str(r.get("trader_type", ""))
            if cd and not any(x in cd.lower() for x in ("999999", "all", "全部")): continue
            if "特定" in nm2 and "非" not in nm2:  # 用「全部交易人」口徑,跳過純特定法人列
                continue
            n5 = _net_from(r, "top5"); n10 = _net_from(r, "top10")
            if n5 is None and n10 is None:  # 另一種欄位風格:buy5/sell5
                ks = {k.lower().replace("_", ""): k for k in r.keys()}
                g = lambda p: numf(r.get(ks.get(p)))
                b5, s5, b10, s10 = g("top5buy") or g("buy5"), g("top5sell") or g("sell5"), \
                                   g("top10buy") or g("buy10"), g("top10sell") or g("sell10")
                if b5 is not None and s5 is not None: n5 = b5 - s5
                if b10 is not None and s10 is not None: n10 = b10 - s10
            if n5 is not None: row(d2)["t5"] = int(n5); got_lt += 1
            if n10 is not None: row(d2)["t10"] = int(n10)
        if not got_lt:
            _s = _fm("TaiwanFuturesOpenInterestLargeTraders", "TX")[:1]
            if _s: print(f"  [diag] FinMind大額欄位: {list(_s[0].keys())}")
    except Exception as e:
        print(f"  [warn] futtab 大額交易人(FinMind): {e}")
    # 期交所值常帶「12,345(10.5%)」格式 → 去括號後再轉數字
    import re as _re6
    _ln = lambda v: numf(_re6.sub(r"\(.*?\)", "", str(v)))
    # 備援觸發:最新交易日缺 t5 就跑(FinMind 有舊資料不代表有今天的)
    if _lw not in T or T[_lw].get("t5") is None:
        try:                               # 備援 1:期交所 openapi(僅當日,靠繼承機制累積)
            arr = get_json("https://openapi.taifex.com.tw/v1/OpenInterestOfLargeTradersFutures", timeout=40) or []
            for r in arr:
                blob = json.dumps(r, ensure_ascii=False)
                if ("臺股期貨" not in blob and "TX" not in blob) or ("週" in blob):
                    continue
                cd = str(r.get("ContractMonth", r.get("到期月份(週別)", "")))
                if cd and not any(x in cd for x in ("999999", "all", "全部", "所有")): continue
                tt = str(r.get("TypeOfTraders", r.get("交易人類別", "")))
                if "特定" in tt or "specific" in tt.lower(): continue   # 只用「全部交易人」列
                ks = {k.replace(" ", ""): k for k in r.keys()
                      if "specific" not in k.lower() and "特定" not in k}  # 排除特定法人欄位
                gl = lambda n2, side: next((_ln(r[v]) for k2, v in ks.items()
                       if n2 in k2 and any(w in k2.lower() for w in side)), None)
                b5, s5 = gl("5", ("買", "buy", "long")), gl("5", ("賣", "sell", "short"))
                b10, s10 = gl("10", ("買", "buy", "long")), gl("10", ("賣", "sell", "short"))
                kd = next((v for k2, v in ks.items() if "日期" in k2 or "date" in k2.lower()), None)
                d2 = r.get(kd) if kd else TODAY.isoformat()
                if b5 is not None and s5 is not None: row(d2)["t5"] = int(b5 - s5)
                if b10 is not None and s10 is not None: row(d2)["t10"] = int(b10 - s10)
            if arr and not any("t5" in v or "t10" in v for v in T.values()):
                print(f"  [diag] 大額交易人欄位樣本: {list(arr[0].keys())[:12]}")
        except Exception as e:
            print(f"  [warn] futtab 大額交易人(期交所openapi): {e}")
    # CSV 備援(近20日可回補歷史):只要近14天有任一天缺 t5 或 t10 就觸發,補回歷史空洞
    _need_backfill = any((v.get("t5") is None or v.get("t10") is None) for v in T.values())
    if _need_backfill:
        try:                               # 備援 2:期交所傳統 CSV(largeTraderFutDown,近20日)
            import csv as _csv2, io as _io2
            rr0 = requests.post("https://www.taifex.com.tw/cht/3/largeTraderFutDown",
                data={"queryStartDate": (TODAY - dt.timedelta(days=20)).strftime("%Y/%m/%d"),
                      "queryEndDate": TODAY.strftime("%Y/%m/%d")},
                headers=UA, timeout=30)
            txt = None
            for enc in ("utf-8-sig", "big5", "cp950", "utf-8"):
                try: txt = rr0.content.decode(enc); break
                except Exception: continue
            rows3 = [r for r in _csv2.reader(_io2.StringIO(txt or rr0.text))
                     if r and any(c.strip() for c in r)]
            hdr = rows3[0] if rows3 else []
            ci = lambda *pats: next((i for i, h in enumerate(hdr)
                                     if all(p in h for p in pats)), None)
            di2, pi2 = ci("日期"), ci("契約")
            mi2, ti2 = (ci("月份") if ci("月份") is not None else ci("週別")), ci("類別")
            b5i, s5i = ci("五", "買"), ci("五", "賣")
            b10i, s10i = ci("十", "買"), ci("十", "賣")
            got3 = 0
            if None not in (di2, pi2, b5i, s5i):
                for rr in rows3[1:]:
                    if len(rr) <= max(b5i, s5i, b10i or 0, s10i or 0): continue
                    if str(rr[pi2]).strip().upper() not in ("TX", "臺股期貨"): continue
                    cd2 = str(rr[mi2]).strip() if mi2 is not None else ""
                    if cd2 and not any(x in cd2 for x in ("999999", "全部", "所有")): continue
                    tt2 = str(rr[ti2]).strip() if ti2 is not None else "0"
                    if tt2 not in ("0", "全部交易人", ""): continue   # 0=全部交易人
                    b5, s5 = _ln(rr[b5i]), _ln(rr[s5i])
                    if b5 is None or s5 is None: continue
                    row(rr[di2])["t5"] = int(b5 - s5); got3 += 1
                    if b10i is not None and s10i is not None:
                        b10, s10 = _ln(rr[b10i]), _ln(rr[s10i])
                        if b10 is not None and s10 is not None:
                            row(rr[di2])["t10"] = int(b10 - s10)
            print(f"  futtab 大額交易人 CSV 備援:+{got3} 日" if got3
                  else f"  [diag] 大額CSV 表頭: {hdr[:10]}")
        except Exception as e:
            print(f"  [warn] futtab 大額交易人(CSV): {e}")

    try:                                   # r1241:寫回永久紀錄(新值覆蓋、缺的不刪)
        for k0, r0 in T.items():
            if not (len(k0) == 10 and k0[4] == "-" and len(r0) >= 3): continue
            h0 = _hist.setdefault(k0, {"d": k0})
            for kk, vv in r0.items():
                if vv is not None: h0[kk] = vv
        os.makedirs("archive", exist_ok=True)
        with open(_FH + ".tmp", "w", encoding="utf-8") as fp:
            json.dump(dict(sorted(_hist.items())), fp, ensure_ascii=False, separators=(",", ":"))
        os.replace(_FH + ".tmp", _FH)
    except Exception as e:
        print(f"  [warn] futtab 永久紀錄寫入: {e}")
    rows = [T[k] for k in sorted(T.keys()) if k >= (TODAY - dt.timedelta(days=26)).isoformat()]
    rows = [r for r in rows if len(r) >= 3][-14:]
    print(f"  期貨籌碼表:{len(rows)} 個交易日(最新 {rows[-1]['d'] if rows else '—'})")
    return rows

CONF_NUM_RULES_PY = [   # 簡報/公告文本的關鍵財務數字(與前端規則同步)
    (r"毛利率[約為達至]?\s*([\d.]+)\s*%", lambda m: f"毛利率 {m.group(1)}%"),
    (r"營業利益率[約為達至]?\s*([\d.]+)\s*%", lambda m: f"營益率 {m.group(1)}%"),
    (r"(?:合併)?營收[^。,,;;\n]{0,10}?([\d,]+(?:\.\d+)?)\s*(兆|億)", lambda m: f"營收 {m.group(1)}{m.group(2)}"),
    (r"(獲利|淨利|稅後(?:純益|淨利))[^。,,\n]{0,10}?(年增|成長|增)\s*([\d.]+)\s*%", lambda m: f"{m.group(1)}{m.group(2)} {m.group(3)}%"),
    (r"(獲利|淨利)[^。,,\n]{0,10}?(年減|衰退|下滑)\s*([\d.]+)\s*%", lambda m: f"{m.group(1)}{m.group(2)} {m.group(3)}%"),
    (r"(?:EPS|每股(?:純益|盈餘))[^。,,\n]{0,8}?([\d.]+)\s*元", lambda m: f"EPS {m.group(1)} 元"),
    (r"資本支出[^。,,\n]{0,12}?([\d,.]+)\s*(億美元|億元|億|兆)", lambda m: f"資本支出 {m.group(1)}{m.group(2)}"),
]
CONF_OUTLOOK_PAT = r"[^。;;\n]{0,40}(展望|預期|預估|目標|指引|看好|審慎|樂觀|成長動能)[^。;;\n]{0,50}"

def conf_enrich(stocks):
    """法說簡報擷取(零成本第一手):近3天開過法說的個股 → 到 MOPS 抓公司上傳的簡報 PDF
    → 抽文字 → 擷取關鍵數字與展望句 → 自動撰寫摘要寫入 s['conf']:
    ai(摘要文字)/nums(數字清單)/pdf(簡報直達連結)。
    MOPS 擋海外 IP → 沿用 proxy.json 自家 Worker 借道;pypdf 未安裝或全部失敗則靜默跳過。"""
    import re as _r, io as _io
    import urllib.parse as _up
    try:
        from pypdf import PdfReader
    except Exception:
        print("  [warn] 法說簡報:pypdf 未安裝,跳過(workflow 需 pip install pypdf)")
        return
    today = dt.date.today()
    targets = []
    for s in stocks:
        c = s.get("conf")
        if not c or c.get("ai"):
            continue
        try:
            d = dt.date.fromisoformat(c["d"])
        except Exception:
            continue
        if today - dt.timedelta(days=3) <= d <= today:
            targets.append((s, d))
    if not targets:
        print("  法說簡報:近3天無新場次,略過")
        return
    _pu = ""
    try:
        import os as _os
        if _os.path.exists("proxy.json"):
            _pu = json.load(open("proxy.json", encoding="utf-8")).get("url", "").strip().rstrip("/")
    except Exception:
        pass
    def _post(url, data):
        routes = [url] + ([_pu + "/?url=" + _up.quote(url, safe="")] if _pu else [])
        for u in routes:
            try:
                r = requests.post(u, data=data, headers=UA, timeout=50)
                if r.ok and len(r.text) > 300:
                    return r.text
            except Exception:
                continue
        return None
    def _get_bytes(url):
        routes = [url] + ([_pu + "/?url=" + _up.quote(url, safe="")] if _pu else [])
        for u in routes:
            try:
                r = requests.get(u, headers=UA, timeout=60)
                if r.ok and r.content[:4] == b"%PDF":
                    return r.content
            except Exception:
                continue
        return None
    n_ok = 0
    for s, d in targets[:8]:                      # 一輪最多處理8檔,控時
        try:
            roc_y = d.year - 1911
            typek = "otc" if s.get("ex") == "otc" else "sii"
            html_txt = _post("https://mopsov.twse.com.tw/mops/web/ajax_t100sb02_1",
                             {"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1",
                              "TYPEK": typek, "year": str(roc_y), "co_id": s["id"]})
            if not html_txt:
                print(f"    {s['id']} 法說查詢頁不通(直連與代理均失敗)")
                continue
            # 找該公司列裡的 PDF 連結(中文簡報優先)
            links = _r.findall(r"href=[\'\"]([^\'\"]+?\.pdf)[\'\"]", html_txt, _r.I)
            if not links:
                links = _r.findall(r"([\w/\.\-]+?/nas/STR/[\w\.\-]+?\.pdf)", html_txt, _r.I)
            if not links:
                print(f"    {s['id']} 查無簡報 PDF 連結(公司可能尚未上傳)")
                continue
            zh = [x for x in links if _r.search(r"[Cc]\.pdf$|_c", x)] or links
            pdf_url = zh[0]
            if pdf_url.startswith("/"):
                pdf_url = "https://mopsov.twse.com.tw" + pdf_url
            elif not pdf_url.startswith("http"):
                pdf_url = "https://mopsov.twse.com.tw/" + pdf_url.lstrip("./")
            blob = _get_bytes(pdf_url)
            if not blob:
                print(f"    {s['id']} 簡報下載失敗:{pdf_url[:80]}")
                continue
            txt = ""
            try:
                rd = PdfReader(_io.BytesIO(blob))
                for pg in rd.pages[:25]:
                    txt += (pg.extract_text() or "") + "\n"
            except Exception as e:
                print(f"    {s['id']} PDF 解析失敗:{str(e)[:60]}")
                continue
            txt = _r.sub(r"\s+", " ", txt)
            if len(txt) < 80:
                print(f"    {s['id']} 簡報為圖片型 PDF(無文字層),無法擷取")
                s["conf"]["pdf"] = pdf_url
                continue
            nums, seen = [], set()
            for pat, fmt in CONF_NUM_RULES_PY:
                for m in _r.finditer(pat, txt):
                    v = fmt(m)
                    if v not in seen:
                        seen.add(v); nums.append(v)
                    if len(nums) >= 8:
                        break
            outlook = []
            for m in _r.finditer(CONF_OUTLOOK_PAT, txt):
                seg = m.group(0).strip()
                if 8 <= len(seg) <= 90 and seg not in outlook:
                    outlook.append(seg)
                if len(outlook) >= 2:
                    break
            sent = [f"依公司上傳之法說簡報:"]
            if nums:
                sent.append("關鍵數字—" + "、".join(nums[:8]) + "。")
            if outlook:
                sent.append("展望相關敘述—「" + "」「".join(outlook) + "」。")
            if not nums and not outlook:
                sent = ["已取得公司法說簡報,惟內文以圖表為主、可擷取文字有限;數字重點請開簡報原文。"]
            s["conf"]["ai"] = " ".join(sent)[:600]
            if nums:
                s["conf"]["nums"] = nums[:8]
            s["conf"]["pdf"] = pdf_url
            n_ok += 1
            print(f"    {s['id']} {s['name']}:簡報擷取成功(數字 {len(nums)}、展望句 {len(outlook)})")
            time.sleep(1.5)
        except Exception as e:
            print(f"    {s['id']} 簡報管線例外:{str(e)[:70]}")
    print(f"  法說簡報:成功撰寫 {n_ok}/{len(targets)} 檔")

def fetch_conf_calendar(stocks):
    """法說會一覽表(主源,v3):MOPS ajax_t100sb02_1 整年清單。
    v3 新增:①候選 0 時把實際表格欄位印進 log(自我診斷,下一輪照真實格式修)
            ②一覽表為空時,改以「產業龍頭逐檔 co_id 探查」補抓(台積電等重點股不再漏)
            ③保留 >600 檔防呆(2026-07-18 假資料事故的教訓)。"""
    import re as _r
    import urllib.parse as _up
    by_id = {s["id"]: s for s in stocks}
    today = dt.date.today()

    def roc_date(txt):
        t = str(txt).strip()
        m2 = _r.search(r"(\d{2,4})[/\-.](\d{1,2})[/\-.](\d{1,2})", t)
        if not m2:
            m2 = _r.match(r"^(\d{3})(\d{2})(\d{2})$", t) or _r.match(r"^(\d{4})(\d{2})(\d{2})$", t)
        if not m2:
            return None
        try:
            y = int(m2.group(1)); y = y + 1911 if y < 1900 else y
            return dt.date(y, int(m2.group(2)), int(m2.group(3)))
        except Exception:
            return None

    _pu = ""
    try:
        import os as _os
        if _os.path.exists("proxy.json"):
            _pu = json.load(open("proxy.json", encoding="utf-8")).get("url", "").strip().rstrip("/")
    except Exception:
        pass
    def _post(url, data):
        for u in ([url] + ([_pu + "/?url=" + _up.quote(url, safe="")] if _pu else [])):
            try:
                r = requests.post(u, data=data, headers=UA, timeout=60)
                if r.ok and len(r.text) > 500:
                    return r.text
            except Exception:
                continue
        return None

    marked = {}
    def absorb(dfs, restrict_sid=None, diag_tag=""):
        got = 0
        for df in dfs:
            cmap = {str(c): c for c in df.columns}     # 🔑 MOPS 表頭是雙層(MultiIndex tuple):
            cols = list(cmap)                          #    比對用字串、取值用原始欄鍵(2026-07-18 [diag] 破案)
            pick = lambda *ns: next((cmap[c] for c in cols if any(n2 in c for n2 in ns)), None)
            k_id  = pick("公司代號", "代號")
            k_d   = pick("召開法人說明會日期", "法人說明會日期", "召開日期")
            if k_d is None or (k_id is None and not restrict_sid):
                continue
            k_t   = pick("召開法人說明會時間", "時間")
            k_loc = pick("召開法人說明會地點", "地點", "場所")
            k_msg = pick("擇要訊息", "擇要")
            for _, r0 in df.iterrows():
                sid = restrict_sid or str(r0.get(k_id, "")).strip().split(".")[0].upper()
                s = by_id.get(sid)
                if not s:
                    continue
                d = roc_date(r0.get(k_d))
                if not d or d > today + dt.timedelta(days=90) or d < today - dt.timedelta(days=14):
                    continue
                cur = marked.get(sid, (None, s.get("conf")))[1]
                if cur:
                    try:
                        cd = dt.date.fromisoformat(cur["d"])
                        if cd >= today and (d < today or d >= cd):
                            continue
                        if cd < today and d < today and d <= cd:
                            continue
                    except Exception:
                        pass
                c = {"d": d.isoformat()}
                for key2, col in (("t", k_t), ("loc", k_loc), ("msg", k_msg)):
                    v = str(r0.get(col, "")).strip() if col is not None else ""
                    if v and v.lower() != "nan":
                        c[key2] = v[:300 if key2 == "msg" else 60]
                c["url"] = "https://mops.twse.com.tw/mops/#/web/t100sb02_1"
                marked[sid] = (s, c)
                got += 1
        return got

    roc_y = today.year - 1911
    for typek in ("sii", "otc"):
        html_txt = _post("https://mopsov.twse.com.tw/mops/web/ajax_t100sb02_1",
                         {"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1",
                          "isQuery": "Y", "TYPEK": typek, "year": str(roc_y)})
        if not html_txt:
            print(f"  [warn] 法說一覽表({typek})不通(直連與代理均失敗)")
            continue
        try:
            dfs = pd.read_html(StringIO(html_txt))
        except Exception as e:
            print(f"  [warn] 法說一覽表({typek})解析失敗: {str(e)[:60]}")
            snippet = _r.sub(r"\s+", " ", html_txt)[:180]
            print(f"  [diag] {typek} 回應片段:{snippet}")
            continue
        got_t = absorb(dfs)
        print(f"  法說一覽表({typek}):候選 {got_t} 筆")
        if got_t == 0:                                   # 🔍 自我診斷:印出真實表格欄位供修正
            for i, df in enumerate(dfs[:3]):
                print(f"  [diag] {typek} 表{i} 欄位:{[str(c)[:22] for c in df.columns][:9]}(rows={len(df)})")
            if "查無" in html_txt:
                print(f"  [diag] {typek} 頁面含「查無」字樣")
        time.sleep(1)

    if not marked:                                       # 🛟 備援:一覽表為空 → 龍頭/大市值逐檔 co_id 探查
        leads = [s for s in stocks if s.get("lead")][:20]
        if not leads:                                    # 龍頭標記在本函式之後才執行 → 改用市值前15(台積電必在)
            def _cap(s):
                try:
                    return float((s.get("co") or {}).get("cap") or 0)
                except Exception:
                    return 0.0
            leads = sorted(stocks, key=_cap, reverse=True)[:15]
        print(f"  一覽表為空 → 改以產業龍頭逐檔探查({len(leads)} 檔)…")
        for s in leads:
            typek = "otc" if s.get("ex") == "otc" else "sii"
            html_txt = _post("https://mopsov.twse.com.tw/mops/web/ajax_t100sb02_1",
                             {"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1",
                              "isQuery": "Y", "TYPEK": typek, "year": str(roc_y), "co_id": s["id"]})
            if not html_txt:
                continue
            try:
                dfs = pd.read_html(StringIO(html_txt))
            except Exception:
                continue
            g = absorb(dfs, restrict_sid=s["id"])
            if g:
                print(f"    {s['id']} {s['name']}:探查到 {g} 場")
            time.sleep(1.2)

    if len(marked) > 600:
        from collections import Counter as _Ct
        top = _Ct(c["d"] for _, c in marked.values()).most_common(1)
        share = top[0][1] / len(marked) if top else 0
        if share > 0.7:                                 # 全市場同一天「開法說」= 假資料特徵(2026-07-18 事故)
            print(f"  [warn] 法說一覽表 {len(marked)} 檔且 {share:.0%} 集中同一日期——判定解析異常,本輪放棄")
            return
        print(f"  法說旺季:{len(marked)} 檔(日期分散,判定為真實清單)")
    for sid, (s, c) in marked.items():
        s["conf"] = c
    print(f"  法說一覽表:標記 {len(marked)} 檔")


def fetch_conf(stocks):
    """法說會:MOPS 重大訊息 opendata CSV(t187ap04_L 上市/_O 上櫃)中「召開法人說明會」公告。
    真實格式已驗證:說明欄含「1.召開法人說明會之日期:115/01/07 2....時間 3....地點 4.擇要訊息...」。
    累積模式:重訊 CSV 為近期滾動快照,新公告寫入 s["conf"],沿用舊值直到過期(開完14天後清除)。"""
    import csv as _c, io as _io, re as _r
    by_id = {s["id"]: s for s in stocks}
    today = dt.date.today()
    # 清除過期(開完超過14天)
    for s in stocks:
        c = s.get("conf")
        if c:
            try:
                if dt.date.fromisoformat(c["d"]) < today - dt.timedelta(days=14):
                    del s["conf"]
            except Exception:
                del s["conf"]
    def roc(txt):
        m2 = _r.search(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", str(txt))
        if not m2:
            return None
        try:
            return dt.date(int(m2.group(1)) + 1911, int(m2.group(2)), int(m2.group(3)))
        except Exception:
            return None
    n = 0
    for url in ("https://mopsfin.twse.com.tw/opendata/t187ap04_L.csv",
                "https://mopsfin.twse.com.tw/opendata/t187ap04_O.csv"):
        try:
            r = requests.get(url, headers=UA, timeout=45)
            r.encoding = "utf-8-sig"
            rows = list(_c.reader(_io.StringIO(r.text)))
            if len(rows) < 2:
                print(f"  [warn] 法說重訊CSV 空:{url.rsplit('/',1)[-1]}")
                continue
            hdr = rows[0]
            gi = lambda name: next((i for i, h in enumerate(hdr) if name in h), None)
            i_id, i_subj, i_desc = gi("公司代號"), gi("主旨"), gi("說明")
            if None in (i_id, i_subj, i_desc):
                print(f"  [diag] 重訊欄位:{hdr[:9]}")
                continue
            for row in rows[1:]:
                if len(row) <= max(i_id, i_subj, i_desc):
                    continue
                desc, subj = row[i_desc], row[i_subj]
                if "法人說明會" not in desc and "法人說明會" not in subj:
                    continue
                s = by_id.get(row[i_id].strip())
                if not s:
                    continue
                md = _r.search(r"召開法人說明會之日期[：:]\s*([\d/]+)", desc)
                d = roc(md.group(1)) if md else None
                if not d or not (today - dt.timedelta(days=14) <= d <= today + dt.timedelta(days=60)):
                    continue
                rank = lambda dd: (0 if dd >= today else 1, abs((dd - today).days))
                cur = s.get("conf")
                if cur:
                    try:
                        if rank(d) >= rank(dt.date.fromisoformat(cur["d"])):
                            continue                       # 既有一筆更近/未來 → 保留
                    except Exception:
                        pass
                mt = _r.search(r"時間[：:]\s*(\d{1,2})\s*時\s*(\d{1,2})\s*分", desc)
                ml = _r.search(r"地點[：:]\s*(.+?)(?:\s*\d\s*[\.、]|\n|$)", desc)
                mm = _r.search(r"擇要訊息[：:]\s*(.+?)(?:\n?\s*\d\s*[\.、]|完整財務|$)", desc, _r.S)
                s["conf"] = {"d": d.isoformat(),
                             "t": f"{int(mt.group(1)):02d}:{int(mt.group(2)):02d}" if mt else "",
                             "loc": (ml.group(1).strip() if ml else "")[:80],
                             "msg": (mm.group(1).strip().replace("\n", " ") if mm else "")[:300],
                             "subj": subj[:90],
                             "url": "https://mops.twse.com.tw/mops/#/web/t100sb02_1"}
                n += 1
        except Exception as e:
            print(f"  [warn] 法說(重訊CSV) {url.rsplit('/',1)[-1]}: {e}")
    print(f"  法說會:標記 {n} 檔")

def fetch_disposal(stocks):
    """處置有價證券公告:標記處置中個股與撮合間隔分鐘。來源:證交所/櫃買公告 OpenAPI。"""
    import re
    by = {s["id"]: s for s in stocks}
    def grab(url, tag):
        n = 0
        try:
            arr = get_json(url, timeout=40)
            if not isinstance(arr, list) or not arr: return 0
            keys = list(arr[0].keys())
            k = lambda *ns: next((x for x in keys if any(n2.lower() in x.lower() for n2 in ns)), None)
            kid  = k("Code", "證券代號", "SecuritiesCompanyCode")
            kper = k("Period", "期間")
            kmea = k("Measure", "措施", "DispositionMeasures")
            if not kid: 
                print(f"  [warn] 處置({tag})欄位不符: {keys[:6]}"); return 0
            for r in arr:
                sid = str(r.get(kid, "")).strip().upper()
                s = by.get(sid)
                if not s: continue
                per = str(r.get(kper, "")).strip() if kper else ""
                mea = str(r.get(kmea, "")).strip() if kmea else ""
                mm = re.search(r"(\d+)\s*分鐘", mea)
                s["disp"] = {"m": int(mm.group(1)) if mm else None,
                             "p": per[:25], "t": mea[:60]}
                n += 1
        except Exception as e:
            print(f"  [warn] 處置公告({tag}): {e}")
        return n
    n1 = grab("https://openapi.twse.com.tw/v1/announcement/punish", "上市")
    n2 = grab("https://www.tpex.org.tw/openapi/v1/tpex_disposal_information", "上櫃")
    print(f"  處置股標記:{n1 + n2} 檔")

def mark_leaders(stocks):
    """產業龍頭標記:各產業「股價×股本」推算市值最大者(排除 ETF/未分類)。"""
    best = {}
    for s in stocks:
        if s.get("market") != "TW" or s.get("etf"): continue
        sec = s.get("sector") or ""
        if sec in ("", "未分類", "ETF", "其他"): continue
        try: cap = float((s.get("co") or {}).get("cap") or 0)
        except Exception: cap = 0
        if not cap or not s.get("price"): continue
        mv = s["price"] * cap / 10.0        # 資本額(面額10元)→ 股數 → 市值
        if sec not in best or mv > best[sec][0]:
            best[sec] = (mv, s["id"])
    ids = {v[1] for v in best.values()}
    for s in stocks:
        if s.get("market") == "TW" and s["id"] in ids:
            s["lead"] = 1
    print(f"  產業龍頭標記:{len(ids)} 個產業")

def fetch_cobasic():
    """公司基本資料(董事長/掛牌/資本額/官網/產業別),全市場。"""
    out = {}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"):
        try:
            arr = get_json(url, timeout=60)
            keys = list(arr[0].keys())
            k = lambda *ns: next((x for x in keys if any(n in x for n in ns)), None)
            kid, kch = k("公司代號"), k("董事長")
            kipo, kcap = k("上市日期", "上櫃日期"), k("實收資本額")
            kweb, kind = k("網址"), k("產業別")
            for r in arr:
                sid = str(r.get(kid, "")).strip()
                if not sid: continue
                out[sid] = {"ch": str(r.get(kch, "") or ""),
                            "ipo": str(r.get(kipo, "") or ""),
                            "cap": str(r.get(kcap, "") or ""),
                            "web": str(r.get(kweb, "") or ""),
                            "ind": str(r.get(kind, "") or "")}
        except Exception as e:
            print(f"  [warn] 公司基本資料: {e}")
    print(f"  公司基本資料:{len(out)} 家")
    return out

import re as _re
def fetch_biz(sid):
    """MOPS 個股基本資料 → 主要經營業務(中文)。"""
    try:
        r = requests.post("https://mopsov.twse.com.tw/mops/web/ajax_t05st03",
            data={"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1",
                  "queryName": "co_id", "inpuType": "co_id", "TYPEK": "all", "co_id": sid},
            headers=UA, timeout=8)
        m = _re.search(r"主要經營業務[\s\S]{0,200}?<td[^>]*>([\s\S]*?)</td>", r.text)
        if m:
            txt = _re.sub(r"<[^>]+>", "", m.group(1))
            txt = _re.sub(r"\s+", " ", txt).strip()
            if len(txt) > 8:
                return txt[:400]
    except Exception:
        pass
    return None

def fetch_targets(stocks):
    """已停用(Yahoo 全面移除)——前端保留 Yahoo 分析師頁外部連結供手動查看。"""
    print("  分析師目標價:略過(Yahoo 已全面停用)")
    return

def load_prev():
    try:
        with open("data.json", encoding="utf-8") as f:
            old = json.load(f)
        return {s["id"]: (s.get("c", {}).get("raw") or {}) for s in old.get("stocks", [])}
    except Exception:
        return {}

# ═══════════════ 評分與訊號 ═══════════════
def avg(a): return sum(a) / len(a)
_TDH = None
def _tdh():
    """r1057:集保多年週資料(archive/tdcc_hist.json.gz:≥400 張 %、總人數…)"""
    global _TDH
    if _TDH is None:
        try:
            import gzip as _gz
            _TDH = json.load(_gz.open("archive/tdcc_hist.json.gz", "rt")).get("s") or {}
        except Exception: _TDH = {}
    return _TDH
_ADJ1 = None
def _adj1():
    """r1056:近 400 天除權息因子(tw_adj.py 產生)——52 週高要用還原價"""
    global _ADJ1
    if _ADJ1 is None:
        try: _ADJ1 = json.load(open("adj1y.json", encoding="utf-8")).get("s") or {}
        except Exception: _ADJ1 = {}
    return _ADJ1

def split_fix(stocks):
    """r1221:近一年有分割/減資(還原因子 <0.7 或 >1.4,例:緯穎 2026-09-02 一拆三)時,
    官方本益比、EPS、股利還是用舊股數算的 → 分割後 135 天內(近四季財報都還是舊股數)用因子換算;
    135~365 天新舊股數混在一起,不換算、改標 chk 讓前端不拿來當條件。"""
    A = _adj1(); today = dt.date.today(); n = 0
    for s in stocks:
        if s.get("market") != "TW" or s.get("spl"): continue
        L = [x for x in (A.get(s["id"]) or []) if (x[1] < 0.7 or x[1] > 1.4)]
        if not L: continue
        d0, f = L[-1][0], L[-1][1]
        try: age = (today - dt.date.fromisoformat(d0)).days
        except Exception: continue
        if age < 0 or age > 365: continue
        if age <= 135:
            if s.get("pe"): s["pe"] = round(s["pe"] / f, 1)
            if s.get("eps"): s["eps"] = round(s["eps"] * f, 2)
            if s.get("fpe"): s["fpe"] = round(s["fpe"] / f, 1)
            dv = s.get("dv")
            if isinstance(dv, dict) and dv.get("c"):
                dv["c"] = round(dv["c"] * f, 2)
                if s.get("price"): dv["y"] = round(dv["c"] / s["price"] * 100, 2)
            s["spl"] = {"d": d0, "f": f}
        else:
            s.pop("pe", None); s.pop("fpe", None)
            if isinstance(s.get("dv"), dict): s["dv"]["chk"] = 1
            s["spl"] = {"d": d0, "f": f, "mix": 1}
        n += 1
    if n: print(f"  分割/減資換算:{n} 檔")

def score_stock(c, bars, rev_bulk, inst, tdcc, tdcc_date, prev, chips=None):
    sid, is_tw = c["id"], c["market"] == "TW"
    o = bars["o"]; closes = [x[3] for x in o]; vols = [x[4] for x in o]
    last = closes[-1]; prev_c = closes[-2] if len(closes) > 1 else last
    n = len(closes)
    out = {"price": round(last, 2), "chg": round(pct(last, prev_c), 2)}

    # 技術面
    if n >= 60:
        ma20, ma60 = avg(closes[-20:]), avg(closes[-60:])
        bias20 = pct(last, ma20)
        vol_ratio = (avg(vols[-5:]) / max(avg(vols[-20:]), 1)) if n >= 20 else 1
        above20, bull = last > ma20, ma20 > ma60
        t = 50 + (12 if above20 else -12) + (12 if bull else -12)
        t += 8 if 0 < bias20 <= 6 else (-6 if bias20 > 10 else (-8 if bias20 < -5 else 0))
        t += 6 if vol_ratio > 1.15 and above20 else 0
        out["t"] = {"score": clamp(t), "kv": {
            "收盤": f"{last:.2f}", "站上20MA": "是" if above20 else "否",
            "20/60MA": "多頭排列" if bull else "空方/糾結",
            "乖離(20MA)": f"{bias20:+.1f}%"},
            "note": ("多頭排列。" if bull else "均線偏弱。")}
        if is_tw:  # 盤中即時警示用的關鍵價位(買進區/突破價/均量)
            h20 = max(x[1] for x in o[-20:])
            z1, z0 = max(ma20, ma60), min(ma20, ma60)
            out["al"] = {"z1": round(z1, 2), "z0": round(z0, 2),
                         "stop": round(z0 * 0.97, 2), "h20": round(h20, 2),
                         "v20": int(avg(vols[-20:])), "bull": 1 if bull else 0}
    else:
        ma20 = avg(closes[-min(20, n):]); ma60 = ma20; bull = None
        out["t"] = {"score": 50, "kv": {"K線累積": f"{n}/60 天"},
                    "note": "K線資料累積中,滿60天後開始評分。"}

    # 基本面(台股)—— 取「本次彙總 vs 站內逐月歷史」較新月份,卡片與營收趨勢圖同源不倒退
    f, f_kv = 50, {}
    rv = latest_rev(sid, rev_bulk, chips) if is_tw else None
    _isfin = bool(re.search(r"金融|保險|銀行|證券|金控", str(c.get("sector") or "")))   # r1137:金融業月營收含投資/匯兌損益,波動與獲利無關 → 不用它打分
    if is_tw and rv and _isfin:
        yoy, ym = rv[0], rv[1]
        f_kv["月營收YoY"], f_kv["資料年月"] = f"{yoy:+.1f}%(金融業不適用)", ym
    elif is_tw and rv:
        yoy, ym = rv[0], rv[1]
        f_kv["月營收YoY"], f_kv["資料年月"] = f"{yoy:+.1f}%", ym
        f += 25 if yoy > 40 else 18 if yoy > 20 else 8 if yoy > 5 else -5 if yoy > -10 else -18
    elif not is_tw:
        f_kv["財報"] = "點下方外部連結查閱"
    out["f"] = {"score": clamp(f), "kv": f_kv or {"月營收": "—"},
                "note": ("美股沒有月營收,這裡不評營收(看個股頁的財報資料)。" if not is_tw else "營收動能強勁。" if f >= 70 else "營收平穩。" if f >= 50 else "營收轉弱。")}   # r1221:美股原本一律寫「營收平穩」

    # 籌碼面
    cs, c_kv, c_raw = 50, {}, {}
    if is_tw:
        if sid in inst:
            v = inst[sid]
            f5, t5 = v["f5"], v["t5"]
            c_kv["外資5日"], c_kv["投信5日"] = f"{f5:+,.0f} 張", f"{t5:+,.0f} 張"
            c_kv["外資20日"], c_kv["投信20日"] = f"{v['f20']:+,.0f} 張", f"{v['t20']:+,.0f} 張"
            if v.get("nd", 0) >= 40:
                c_kv["外資60日"] = f"{v['f60']:+,.0f} 張"
            if v.get("fst", 0) >= 3:
                c_kv["外資連買"] = f"{v['fst']} 日"
            c_raw["f5"], c_raw["t5"] = int(f5), int(t5)
            c_raw["f20"], c_raw["t20"] = int(v["f20"]), int(v["t20"])
            c_raw["fst"] = int(v.get("fst", 0))
            cs += 15 if f5 > 0 else (-10 if f5 < 0 else 0)   # r1137:外資 5 日 = 0(冷門股沒交易)原本當賣超扣 10 分
            cs += 12 if t5 > 0 else (-6 if t5 < 0 else 0)
        _bd = (chips or {}).get(sid, {}).get("bd") or []; _bp = (chips or {}).get(sid, {}).get("bp") or []
        if len(_bd) >= 1 and len(_bp) == len(_bd) and _bp[-1] is not None:   # r1137:改用分片已排好序的週序列(集保回舊週檔時原本會把週增減算反)
            big = float(_bp[-1]); c_raw["big"], c_raw["big_date"] = big, str(_bd[-1])
            if len(_bp) >= 2 and _bp[-2] is not None:
                c_raw["bigw"] = round(big - float(_bp[-2]), 2)
            if "bigw" in c_raw:
                c_kv["400張大戶"] = f"{big:.1f}%(週{c_raw['bigw']:+.2f})"
                cs += 12 if c_raw["bigw"] > 0 else (-8 if c_raw["bigw"] < 0 else 0)
            else:
                c_kv["400張大戶"] = f"{big:.1f}%"
    else:
        hi130 = max(x[1] for x in o)
        off = pct(last, hi130)
        c_kv["距波段高點"] = f"{off:+.1f}%"
        cs += 10 if off > -8 else (-8 if off < -20 else 0)
    if is_tw:                                                 # r1057:集保近 4 週(400 張大戶 %、股東人數)
        try:
            th = _tdh().get(sid)
            if th and len(th.get("d") or []) >= 5 and th["p"][-5]:
                import datetime as _dt
                if (_dt.date.fromisoformat(th["d"][-1]) - _dt.date.fromisoformat(th["d"][-5])).days <= 35:
                    c_raw["bw4"] = round(th["b4"][-1] - th["b4"][-5], 2)
                    c_raw["pw4"] = round((th["p"][-1] / th["p"][-5] - 1) * 100, 2)
                    c_raw["tdw"] = th["d"][-1]
        except Exception:
            pass
    out["c"] = {"score": clamp(cs), "kv": c_kv or {"籌碼": "—"}, "raw": c_raw,
                "note": "籌碼偏多。" if cs >= 68 else "籌碼中性。" if cs >= 45 else "籌碼偏空。"}

    # 訊號(伺服器端計算,首頁機會雷達直接使用)
    T = round(out["f"]["score"]*0.40 + out["c"]["score"]*0.35 + out["t"]["score"]*0.25)
    sig = []
    # r1057:舊「大戶進場」(400 張大戶週增 ≥0.7 個百分點)實測 +0.41%、前段 +0.07% → 沒效果,改用下面 n≥250 區塊的籌碼集中版
    if n >= 60:
        c60 = closes[-60:]
        prior = c60[-45:-5] if len(c60) >= 45 else c60[:-5]
        if prior:
            hi, lo = max(prior), min(prior)
            if last > hi and lo and (hi - lo) / lo < 0.15 and T >= 65:
                sig.append({"type": "break", "label": "突破整理區",
                    "desc": f"站上平台高點 {hi:.1f},整理區間僅 {(hi-lo)/lo*100:.0f}%,綜合 {T} 分"})
    # r1056:🎯 回檔機會、💪 三力強勢 改良版(2012~2026 全市場實測,2012-18 挑規則、2019-26 驗證)
    #   舊版:回檔機會 −0.33%、三力強勢 +0.32%(之後 20 天比大盤,年份不穩)→ 都沒效果,換成下面兩條
    #   💪 三力強勢:營收年增 >20% + 外資或投信 5 日買超 + 離 52 週高 ≤5% + 均線多頭 → +1.95%(訓練 +1.84 / 驗證 +2.02,14/14 年;60 天 +4.44%)
    #   🎯 回檔機會:均線多頭、離 52 週高 5~15%、回到月線 ±3%、營收年增 >20% → +1.04%(訓練 +0.95 / 驗證 +1.11,14/14 年;60 天 +2.81%)
    if is_tw and n >= 250:
        try:
            yoy_ = rv[0] if rv else None
            AJ = _adj1().get(sid) or []; ds_ = bars.get("d") or []
            def fa(i):
                d_ = ds_[i] if i < len(ds_) else None
                if not d_ or not AJ: return 1.0
                f_ = 1.0
                for x_ in AJ:
                    if d_ < x_[0]: f_ *= x_[1]
                return f_
            hi250 = max(o[i][1] * fa(i) for i in range(n - 250, n))
            phi = max(o[i][1] * fa(i) for i in range(n - 251, n - 1))
            pth = last / hi250 if hi250 else 0
            ma240 = avg(closes[-240:]); ma60p = avg(closes[-65:-5])
            trend = last > ma60 and last > ma240 and ma60 > ma60p
            b20 = pct(last, ma20); new52 = last > phi
            inst_ok = c_raw.get("f5", 0) > 0 or c_raw.get("t5", 0) > 0
            liq_ok = avg(vols[-20:]) * last >= 20000                    # 20 日均成交值 ≥ 2,000 萬(回測同條件)
            who = "、".join(x for x, k in (("外資", "f5"), ("投信", "t5")) if c_raw.get(k, 0) > 0)
            if liq_ok and yoy_ is not None and yoy_ > 20 and inst_ok and pth >= 0.95 and trend:
                sig.append({"type": "strong", "label": "三力強勢" + ("・創52週新高" if new52 else ""),
                    "desc": f"營收年增 {yoy_:+.0f}%・{who} 5 日買超・離 52 週高 {(pth-1)*100:.1f}%、均線多頭"
                            + ("・今天創 52 週新高" if new52 else "")
                            + f"——實測之後 20 天平均比大盤 {'+2.46' if new52 else '+1.95'}%(14/14 年;約一半個股會輸大盤,宜分散)"})
            bw4, pw4 = c_raw.get("bw4"), c_raw.get("pw4")
            #   🐋 大戶進場(籌碼集中):近 4 週 400 張大戶 +1 個百分點以上、股東人數減 3% 以上、離 52 週高 ≤10%
            #      → +2.10%(訓練 +1.48 / 驗證 +2.28,12/12 年;60 天 +5.27%)。舊版只看大戶週增 +0.41% 沒效果
            _tdw = str(c_raw.get('tdw', ''))
            _tdw_fresh = bool(_tdw) and (dt.date.today() - dt.date.fromisoformat(_tdw[:10])).days <= 14 if len(_tdw) >= 10 else False   # r1218:集保資料超過 2 週就不當今天的訊號
            if liq_ok and _tdw_fresh and bw4 is not None and pw4 is not None and bw4 >= 1 and pw4 <= -3 and pth >= 0.9:
                sig.append({"type": "whale", "label": "大戶進場",
                    "desc": f"集保 {str(c_raw.get('tdw',''))[5:].replace('-','/')}:近 4 週 400 張大戶 +{bw4:.1f} 個百分點、股東人數 {pw4:+.1f}%(籌碼集中)・離 52 週高 {(pth-1)*100:.1f}%"
                            + "——實測之後 20 天平均比大盤 +2.10%(12/12 年;約一半個股會輸大盤,宜分散)"})
            if liq_ok and yoy_ is not None and yoy_ > 20 and trend and 0.85 <= pth < 0.95 and abs(b20) <= 3:
                sig.append({"type": "dip", "label": "回檔機會",
                    "desc": f"強勢股回到月線 {ma20:.1f}(乖離 {b20:+.1f}%)・離 52 週高 {(pth-1)*100:.1f}%・營收年增 {yoy_:+.0f}%"
                            + "——實測之後 20 天平均比大盤 +1.04%(14/14 年;約一半個股會輸大盤,宜分散)"})
            # r1230 🌋 底部爆量長紅:跌很久(離 120 日高 ≥30%、季線下彎、價在季線下)+ 在底部(離 60 日低 ≤10%)+ 量 ≥2 倍 20 日均量 + 收紅 ≥3%
            #   回測 2016~2026(bottom_vol_study):大盤一起大跌(流動股站上季線 <35%)時 60 天平均 +16.8%、勝率 73%(216 次),
            #   同樣在底部但沒爆量長紅的 +9.0%/62%;兩段期間、逐年都正。大盤沒跌夠時 −1.0%/39%,跟沒訊號一樣 → 前端依當天寬度標有效/參考
            hi120 = max(o[i][1] * fa(i) for i in range(n - 120, n)); lo60 = min(o[i][2] * fa(i) for i in range(n - 60, n))
            cA_ = [closes[i] * fa(i) for i in range(n - 80, n)]; ma60a = avg(cA_[-60:]); ma60p20 = avg(cA_[:60]); vr_ = vols[-1] / max(avg(vols[-21:-1]), 1); up_ = closes[-1] / closes[-2] - 1 if closes[-2] else 0
            if liq_ok and hi120 and last <= hi120 * 0.70 and last < ma60a < ma60p20 and last <= lo60 * 1.10 and vr_ >= 2 and up_ >= 0.03:
                sig.append({"type": "bvol", "label": "底部爆量長紅",
                    "desc": f"離 120 日高 {(last/hi120-1)*100:.0f}%、在近 60 日低點附近,今天量 {vr_:.1f} 倍、收紅 {up_*100:+.1f}%"
                            + "——實測只在大盤一起大跌時有效:之後 60 天平均 +16.8%、73% 上漲(沒爆量的底部 +9.0%);大盤沒跌夠時跟沒訊號一樣",
                    "vr": round(vr_, 1), "up": round(up_ * 100, 1)})
        except Exception:
            pass
    if sig: out["sig"] = sig
    return out

# ═══════════════ 個股新聞(訊號股 + 精選 + 評分前段班)═══════════════
def fetch_stock_news(stocks, cap=150, per=3):
    import xml.etree.ElementTree as ET, html as H
    def T(s): return round(s["f"]["score"]*.40 + s["c"]["score"]*.35 + s["t"]["score"]*.25)
    cands = [s for s in stocks if s.get("sig") or s["id"] in THESIS]
    rest = sorted([s for s in stocks if s not in cands and s.get("price") is not None],
                  key=T, reverse=True)
    targets = (cands + rest)[:cap]
    got = 0
    for s in targets:
        q = requests.utils.quote(f'"{s["name"]}" {("股價" if s["market"]=="TW" else "stock")}')
        url = (f"https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
        try:
            root = ET.fromstring(requests.get(url, headers=UA, timeout=15).content)
            items = []
            for it in root.iter("item"):
                title = H.unescape(it.findtext("title") or "")
                parts = title.rsplit(" - ", 1)
                items.append({"t": parts[0][:80], "s": parts[1] if len(parts) > 1 else "",
                              "l": it.findtext("link") or "#",
                              "d": (it.findtext("pubDate") or "")[5:16]})
                if len(items) >= per: break
            if items:
                s["news"] = items; got += 1
                for it in items:   # 漲價/缺料題材掃描
                    if _re.search(r"(漲價|調漲|喊漲|缺料|缺貨|供不應求|急單|報價(上|調)漲|價格勁揚|吃緊|漲勢延續)", it["t"]):
                        sig = s.setdefault("sig", [])
                        if not any(g.get("type") == "price" for g in sig):
                            sig.append({"type": "price", "label": "漲價/缺料",
                                        "desc": "新聞:" + it["t"][:60]})
                        break
        except Exception:
            pass
        time.sleep(0.5)
    print(f"  個股新聞:{got}/{len(targets)} 檔")

# ═══════════════ 市場總覽 / 新聞 ═══════════════
def stooq_index(sym):
    d1 = (TODAY - dt.timedelta(days=15)).strftime("%Y%m%d")
    df = pd.read_csv(StringIO(requests.get(
        f"https://stooq.com/q/d/l/?s={sym}&d1={d1}&d2={TODAY:%Y%m%d}&i=d",
        headers=UA, timeout=20).text))
    if "Close" not in df.columns or len(df) < 2: return None
    v, p = float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
    return round(v, 2), round(pct(v, p), 2)

def fred_last2(series):
    """FRED 官方 API:取該系列最近兩個有效值 → (最新值, 日變動%)。需 FRED_API_KEY。"""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        return None
    d2 = TODAY
    d1 = d2 - dt.timedelta(days=25)
    j = get_json("https://api.stlouisfed.org/fred/series/observations",
                 params={"series_id": series, "api_key": key, "file_type": "json",
                         "observation_start": d1.isoformat(),
                         "observation_end": d2.isoformat()}, timeout=30)
    vals = []; dts = []
    for o in (j or {}).get("observations", []):
        v = numf(o.get("value"))
        if v is not None:
            vals.append(v); dts.append(o.get("date"))
    if len(vals) < 2:
        return None
    return round(vals[-1], 2), round(pct(vals[-1], vals[-2]), 2), dts[-1]   # r1218:多回傳資料日期,前端標「幾月幾日收盤」

def _roc_iso(x):
    t = "".join(ch for ch in str(x) if ch.isdigit())
    if len(t) == 7: return f"{int(t[:3])+1911}-{t[3:5]}-{t[5:7]}"
    if len(t) == 8: return f"{t[:4]}-{t[4:6]}-{t[6:8]}"
    return None

def fetch_div_calendar():
    """r707 除權息行事曆(未來 60 天):證交所 TWT48U_ALL(預告)+ 櫃買 exright_prepost。
    回傳 [{id,name,d,t('息'/'權'/'權息'),cash}] 依日期排序。"""
    out = {}
    def absorb(arr, tag):
        n0 = len(out)
        for r in (arr or []):
            if not isinstance(r, dict): continue
            norm = {"".join(str(k).lower().split()): k for k in r}
            kid = norm.get("code") or norm.get("securitiescompanycode")
            kdt = norm.get("date"); knm = norm.get("name") or norm.get("companyname")
            ket = norm.get("exdividend") or norm.get("exrightsdiviend") or norm.get("exrightsdividend")
            kcd = norm.get("cashdividend")
            if not (kid and kdt): continue
            sid = str(r.get(kid, "")).strip().upper()
            d = _roc_iso(r.get(kdt))
            if not sid or not d or not (2 <= len(sid) <= 6): continue
            if d < TODAY.isoformat() or d > (TODAY + dt.timedelta(days=60)).isoformat(): continue
            t = str(r.get(ket, "") or "").replace("除", "").strip() or "息"
            cash = numf(r.get(kcd)) if kcd else None
            key = (sid, d)
            if key not in out or (cash and not out[key]["cash"]):
                out[key] = {"id": sid, "name": str(r.get(knm, "") or "").strip(), "d": d,
                            "t": t, "cash": round(cash, 3) if cash else None}
        print(f"  除權息行事曆({tag}):累計 {len(out)} 筆(+{len(out)-n0})")
    try:
        absorb(get_json("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL", timeout=50), "上市")
    except Exception as e:
        print(f"  [warn] 除權息 上市: {e}")
    try:
        absorb(get_json("https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost", timeout=50), "上櫃")
    except Exception as e:
        print(f"  [warn] 除權息 上櫃: {e}")
    return sorted(out.values(), key=lambda x: x["d"])

def fetch_pcr():
    """r707 選擇權 Put/Call 未平倉比(期交所開放資料 CSV,近 10 個交易日)。
    回傳 {"v":最新, "chg":與前日差, "h":[[iso,ratio]...新到舊反轉為舊到新]} 或 None。"""
    try:
        r = requests.get("https://www.taifex.com.tw/data_gov/taifex_open_data.asp?data_name=PutCallRatio",
                         headers=UA, timeout=30)
        txt = r.content.decode("utf-8", errors="ignore")
        rows = [x.split(",") for x in txt.strip().splitlines()[1:] if x.count(",") >= 6]
        h = []
        for c in rows:
            d = _roc_iso(c[0]); v = numf(c[6])
            if d and v is not None: h.append([d, v])
        h = sorted(h)[-10:]
        if len(h) < 2: return None
        print(f"  P/C 未平倉比:{h[-1][1]}({h[-1][0]})")
        return {"v": h[-1][1], "chg": round(h[-1][1] - h[-2][1], 2), "h": h}
    except Exception as e:
        print(f"  [warn] PCR: {e}")
        return None

def fetch_eps_bulk():
    """r707 最新一季 EPS(基本每股盈餘,元):證交所/櫃買 openapi 綜合損益(一般業+金融業)。
    回傳 {sid:(季別,eps)};逐季累積於 chips 的 qe_d/qe,供日後本益比河流圖。"""
    out = {}
    urls = ["https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci",
            "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_basi",
            "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci",
            "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_basi"]
    for url in urls:
        try:
            arr = get_json(url, timeout=60)
            if not (isinstance(arr, list) and arr): continue
            keys = list(arr[0].keys())
            k_id = next((k for k in keys if "代號" in k), None)
            k_y = next((k for k in keys if "年度" in k), None)
            k_s = next((k for k in keys if k.strip() == "季別" or "季" in k), None)
            k_e = next((k for k in keys if "每股盈餘" in k), None)
            if None in (k_id, k_e): continue
            n0 = len(out)
            for r in arr:
                sid = str(r.get(k_id, "")).strip()
                e = numf(r.get(k_e))
                if not sid or e is None: continue
                y = int(numf(r.get(k_y)) or 0); y = y + 1911 if 0 < y < 1900 else y
                q = int(numf(r.get(k_s)) or 0)
                if not (y > 1900 and 1 <= q <= 4): continue
                out[sid] = (f"{y}Q{q}", round(e, 2))
            print(f"  季EPS:{url.rsplit('/',1)[-1]} +{len(out)-n0}")
        except Exception as e:
            print(f"  [warn] 季EPS {url.rsplit('/',1)[-1]}: {e}")
    print(f"  季EPS 合計 {len(out)} 家")
    return out

def append_eps(chips, cur):
    """把最新季 EPS append 進籌碼分片(qe_d 季別 / qe 值),同季覆蓋、保留 12 季。
    r1128:openapi 的 EPS 是『資料截止季度』累計(2330 2026Q2 = 49.33 是上半年)→ 優先用 FinMind 單季 EPS,
          沒有就用同年前幾季(已存的單季)拆,拆不了就先不寫。"""
    n = 0; n_fm = n_dv = n_skip = 0
    for sid, (q, e) in (cur or {}).items():
        c = chips.setdefault(sid, {})
        qd = c.get("qe_d") or []; qe = c.get("qe") or []
        y, s_ = int(q[:4]), int(q[-1])
        qec = c.setdefault("qec", {})                        # r1137:另存 openapi 的「累計 EPS」序列 → 單季 = 本季累計 − 上季累計(不必整年前幾季都有)
        if e is not None:
            qec[q] = round(float(e), 2)
            if len(qec) > 12:
                for k_ in sorted(qec)[:-12]: qec.pop(k_, None)
        fe = _FM_EPS.get((q, sid))
        pq1 = f"{y}Q{s_ - 1}" if s_ > 1 else None
        if fe is not None and (s_ == 1 or e is None or fe < e * 0.999 or e <= 0): e = fe; n_fm += 1   # r1137:單季 EPS 必小於同季累計,否則 FinMind 那份也是累計
        elif s_ > 1 and pq1 in qec and e is not None:
            e = round(e - qec[pq1], 2); n_dv += 1
        elif s_ > 1:
            prevq = [f"{y}Q{i}" for i in range(1, s_)]
            pos = {qd[i]: i for i in range(len(qd))}
            if all(p in pos and qe[pos[p]] is not None for p in prevq):
                e = round(e - sum(qe[pos[p]] for p in prevq), 2); n_dv += 1
            else:
                n_skip += 1
                if qd and qd[-1] == q and qe[-1] is not None and e and abs(qe[-1] - e) < 0.011:   # r1133:之前存的是累計值 → 拿掉
                    qd.pop(); qe.pop(); c["qe_d"], c["qe"] = qd, qe
                continue
        if qd and qd[-1] == q:
            qe[-1] = e
        else:
            qd.append(q); qe.append(e); n += 1
        c["qe_d"], c["qe"] = qd[-12:], qe[-12:]
    # r1133:櫃買 openapi 在 GH 機房常抓不到(上櫃 867 檔一直沒有季 EPS)→ FinMind 全市場的單季 EPS 補上 openapi 沒給的
    n_fb = 0
    for (q, sid), fe in list(_FM_EPS.items()):
        if sid in (cur or {}) or sid not in chips or fe is None: continue
        c = chips[sid]; qd = c.get("qe_d") or []; qe = c.get("qe") or []
        if q in qd:
            if qe[qd.index(q)] != fe: qe[qd.index(q)] = fe
            continue
        if qd and q < qd[-1]: continue
        qd.append(q); qe.append(fe); n_fb += 1
        c["qe_d"], c["qe"] = qd[-12:], qe[-12:]
    print(f"  季EPS:新增 {n} 家新一季(FinMind 單季 {n_fm}、累計拆單季 {n_dv}、無法拆先不寫 {n_skip});openapi 沒給、FinMind 補 {n_fb} 家")

def build_health(hist, chips, comps, extra):
    """r707 🩺 資料健康度:各資料源最後日期+覆蓋率+紅黃綠;寫進 data.json['health']。"""
    now_tp = dt.datetime.utcnow() + dt.timedelta(hours=8)
    # r903:台股休市日(颱風假另計)不算缺資料——避免中秋/國慶等假日後健康度誤報「warn」
    try:                                                   # r904:改讀 holidays.json(證交所官方+資料推斷)
        with open("holidays.json", encoding="utf-8") as _hf: TW_HOLI = set((json.load(_hf).get("tw") or {}).keys())
    except Exception:
        TW_HOLI = {"2026-09-25", "2026-09-28", "2026-10-09", "2026-10-26", "2026-12-25", "2027-01-01"}
    def _off(d): return d.weekday() >= 5 or d.isoformat() in TW_HOLI
    def last_td(back=0):
        d = now_tp.date()
        if now_tp.hour < 15: d -= dt.timedelta(days=1)
        while _off(d): d -= dt.timedelta(days=1)
        for _ in range(back):
            d -= dt.timedelta(days=1)
            while _off(d): d -= dt.timedelta(days=1)
        return d.isoformat()
    exp0, exp2 = last_td(0), last_td(2)
    items = []
    def add(k, label, last, note, ok_if, warn_if):
        st = "ok" if (last and last >= ok_if) else ("warn" if (last and last >= warn_if) else "bad")
        items.append({"k": k, "label": label, "last": last or "—", "note": note, "st": st})
    from collections import Counter
    def mode_last(ids):
        c = Counter(((hist.get(i) or {}).get("d") or [None])[-1] for i in ids)
        c.pop(None, None)
        return (c.most_common(1)[0] if c else (None, 0))
    tw_ids = [c["id"] for c in comps if c["market"] == "TW"]
    us_ids = [c["id"] for c in comps if c["market"] == "US"]
    l, n = mode_last(tw_ids); add("ktw", "台股日K", l, f"{n}/{len(tw_ids)} 檔在最新日", exp0, exp2)
    l, n = mode_last(us_ids)
    exp_us = last_td(1)
    add("kus", "美股日K", l, f"{n}/{len(us_ids)} 檔在最新日", exp_us, last_td(3))
    tse = [c["id"] for c in comps if c.get("ex") == "tse" and not c.get("etf")]
    otc = [c["id"] for c in comps if c.get("ex") == "otc" and not c.get("etf")]
    def inst_stat(ids):
        c = Counter(((chips.get(i) or {}).get("d") or [None])[-1] for i in ids)
        have = sum(v for k2, v in c.items() if k2)
        c.pop(None, None)
        m = c.most_common(1)[0][0] if c else None
        return m, have
    l, n = inst_stat(tse); add("itse", "上市法人", l, f"{n}/{len(tse)} 檔有資料", exp0, exp2)
    l, n = inst_stat(otc); add("iotc", "上櫃法人", l, f"{n}/{len(otc)} 檔有資料", exp0, exp2)
    if n < len(otc) * 0.5 and items[-1]["st"] == "ok": items[-1]["st"] = "warn"
    bd = max(( ((chips.get(i) or {}).get("bd") or ["0"])[-1] for i in tse[:200]), default=None)
    bdi = _roc_iso(bd) if bd and bd != "0" else None
    add("tdcc", "大戶週資料", bdi, "每週六更新", (now_tp.date() - dt.timedelta(days=8)).isoformat(), (now_tp.date() - dt.timedelta(days=16)).isoformat())
    rm = max((((chips.get(i) or {}).get("rm") or ["0"])[-1] for i in tse[:200]), default=None)
    exp_rm = (now_tp.date().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m") if now_tp.day > 12 else (now_tp.date().replace(day=1) - dt.timedelta(days=32)).strftime("%Y-%m")
    add("rev", "月營收", rm if rm != "0" else None, "每月 10 日後齊", exp_rm, "2000-01")
    for k, lab, v in (("div", "除權息行事曆", extra.get("divcal")), ("pcr", "P/C 比", extra.get("pcr")), ("aip", "AI Pick", extra.get("aip"))):
        items.append({"k": k, "label": lab, "last": (extra.get(k + "_last") or ("有" if v else "—")),
                      "note": extra.get(k + "_note") or "", "st": "ok" if v else "warn"})
    return {"t": now_tp.strftime("%Y-%m-%d %H:%M"), "items": items}

def _twse_month_close(ym):
    """該月(YYYYMM)加權指數月收盤(FMTQIK 最後一筆);失敗回 None。"""
    try:
        j = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={ym}01&response=json", timeout=40)
        data = (j or {}).get("data") or []
        fields = (j or {}).get("fields") or []
        ti = _pick(fields, "發行量加權股價指數")
        if ti is None: ti = 4
        vals = [numf(r[ti]) for r in data if len(r) > ti and numf(r[ti]) is not None]
        return round(vals[-1], 2) if vals else None
    except Exception:
        return None


def fred_monthly(series, years=6):
    """FRED 月頻(期末值)序列 → ({'d':['YYYY-MM'...],'c':[...]}) 或 None。"""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key: return None
    try:
        j = get_json("https://api.stlouisfed.org/fred/series/observations",
                     params={"series_id": series, "api_key": key, "file_type": "json",
                             "frequency": "m", "aggregation_method": "eop",
                             "observation_start": dt.date(TODAY.year - years, TODAY.month, 1).isoformat(),
                             "observation_end": TODAY.isoformat()}, timeout=40)
        d, c = [], []
        for o in (j or {}).get("observations", []):
            v = numf(o.get("value"))
            if v is not None:
                d.append(str(o.get("date", ""))[:7]); c.append(round(v, 2))
        return {"d": d, "c": c} if len(d) >= 12 else None
    except Exception:
        return None


def fetch_index_hist(prev):
    """r708 大盤歷史月線(近 6 年):加權指數(TWSE FMTQIK 逐月,增量)+ S&P500/那斯達克(FRED 月頻)。
    首次建檔一次抓 72 個月(約 40 秒),之後每班只補當月與缺月。"""
    out = prev if isinstance(prev, dict) else {}
    tw = out.get("tw") or {"d": [], "c": []}
    m = {d: c for d, c in zip(tw.get("d") or [], tw.get("c") or [])}
    start = dt.date(TODAY.year - 6, TODAY.month, 1)
    cur = start; want = []
    this_ym = f"{TODAY:%Y-%m}"
    while cur <= TODAY.replace(day=1):
        ym = f"{cur:%Y-%m}"
        if ym not in m or ym == this_ym: want.append(ym)
        cur = (cur.replace(day=28) + dt.timedelta(days=6)).replace(day=1)
    # r709:洞在「任何位置」都要補——首班被證交所限流漏掉的中段月份,由舊到新每班磨 6 個月;
    #       當月永遠重抓(月中收盤會變)。r708 舊邏輯只看最近 4 個月,中段 20 個月的洞永遠補不回來。
    if len(want) > 6 and len(m) >= 12:
        old_first = [ym for ym in want if ym != this_ym][:5]
        want = old_first + ([this_ym] if this_ym in want else [])
    got = 0
    for ym in want:
        v = _twse_month_close(ym.replace("-", ""))
        time.sleep(0.7)
        if v is None:                        # 疑似限流 → 退避後重試一次
            time.sleep(2.0)
            v = _twse_month_close(ym.replace("-", ""))
            time.sleep(0.7)
        if v is not None: m[ym] = v; got += 1
    ks = sorted(m)[-72:]
    out["tw"] = {"d": ks, "c": [m[k] for k in ks]}
    # r717:櫃買指數月線維護——歷史由瀏覽器一次回補(r716);當月由 openapi tpex_index 續寫(GitHub IP 可通)
    try:
        oc = out.get("otc")
        if isinstance(oc, dict) and oc.get("d"):
            arr = get_json("https://www.tpex.org.tw/openapi/v1/tpex_index", timeout=40)
            if isinstance(arr, list) and arr:
                v = numf(arr[-1].get("Close")); dt8 = str(arr[-1].get("Date", "")).strip()
                if v and len(dt8) == 8:
                    ym2 = f"{dt8[:4]}-{dt8[4:6]}"
                    m2 = {d2: c2 for d2, c2 in zip(oc["d"], oc["c"])}
                    m2[ym2] = round(v, 2)
                    ks2 = sorted(m2)[-72:]
                    out["otc"] = {"d": ks2, "c": [m2[k2] for k2 in ks2]}
                    print(f"  櫃買月線:{ym2}={v}(共 {len(ks2)} 月)")
    except Exception as e:
        print(f"  [warn] 櫃買月線: {e}")
    # r718:費城半導體(^SOX)月線——FRED 無此系列;Yahoo chart 月頻直取 6 年(GitHub IP 可通,美股K備援同源)。
    #       每班整段重抓覆蓋(1 支請求),失敗則保留前值。
    try:
        j = get_json("https://query1.finance.yahoo.com/v8/finance/chart/%5ESOX",
                     params={"range": "6y", "interval": "1mo"}, timeout=50)
        res = (((j or {}).get("chart") or {}).get("result") or [None])[0]
        ts3 = (res or {}).get("timestamp") or []
        cl3 = ((((res or {}).get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
        m3 = {}
        for t3, v3 in zip(ts3, cl3):
            if v3:
                m3[dt.datetime.utcfromtimestamp(t3).strftime("%Y-%m")] = round(v3, 2)
        if len(m3) >= 12:
            k3 = sorted(m3)[-72:]
            out["sox"] = {"d": k3, "c": [m3[x3] for x3 in k3]}
            print(f"  費半月線 ← Yahoo:{k3[-1]}={m3[k3[-1]]}(共 {len(k3)} 月)")
    except Exception as e:
        print(f"  [warn] 費半月線: {e}")
    for name, sid in (("spx", "SP500"), ("ndx", "NASDAQCOM")):
        r = fred_monthly(sid)
        if r: out[name] = {"d": r["d"][-72:], "c": r["c"][-72:]}
        time.sleep(0.3)
    print(f"  大盤月線史:台股 {len(out['tw']['d'])} 個月(本班補 {got})・SPX {len((out.get('spx') or {}).get('d') or [])}・NDX {len((out.get('ndx') or {}).get('d') or [])}")
    return out


def fetch_macro():
    idx = []
    # v2:Stooq 會擋 GitHub Actions 機房(fetch_yext 同款教訓),不再作為主源。
    # 加權指數 → 證交所官方 FMTQIK(當月每日大盤統計,收盤約 15:00 後含當日)
    try:
        def _fmtqik_closes(ym):
            j = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
                         f"?date={ym}01&response=json", timeout=40)
            data = (j or {}).get("data") or []
            fields = (j or {}).get("fields") or []
            ti = _pick(fields, "發行量加權股價指數")
            if ti is None: ti = 4
            return [numf(r[ti]) for r in data if len(r) > ti and numf(r[ti]) is not None]
        closes = _fmtqik_closes(f"{TODAY:%Y%m}")
        if len(closes) < 2:   # 月初交易日不足 → 前接上月
            pm = (TODAY.replace(day=1) - dt.timedelta(days=1))
            closes = _fmtqik_closes(f"{pm:%Y%m}") + closes
        if len(closes) >= 2:
            idx.append({"name": "加權指數", "val": round(closes[-1], 2),
                        "chg": round(pct(closes[-1], closes[-2]), 2)})
            print(f"  加權指數 ← TWSE FMTQIK({closes[-1]:,.2f})")
    except Exception as e:
        print(f"  [warn] 加權指數 FMTQIK: {e}")
    # 櫃買指數 → 櫃買中心官方 openapi(收盤後含當日;欄位防禦式解析)
    try:
        arr = get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainborad_highlight",
                       timeout=40) or []
        r0 = arr[0] if isinstance(arr, list) and arr else (arr if isinstance(arr, dict) else None)
        if r0:
            kv = lambda *ns: next((r0[k] for k in r0 if all(n in k for n in ns)), None)
            v = numf(kv("指數"))
            chg = numf(kv("漲跌", "%")) or numf(kv("漲跌", "百分"))
            if v is None:
                print(f"  [diag] 櫃買 highlight 欄位: {list(r0.keys())[:10]}")
            else:
                if chg is None:
                    d0 = numf(kv("漲跌"))
                    chg = round(d0 / (v - d0) * 100, 2) if d0 is not None and v != d0 else 0.0
                idx.append({"name": "櫃買指數", "val": round(v, 2), "chg": round(chg, 2)})
                print(f"  櫃買指數 ← TPEx openapi({v})")
    except Exception as e:
        print(f"  [warn] 櫃買指數 TPEx: {e}")
    # 美股 → FRED 聯準會官方(零被擋風險;T+0~T+1 更新,盤中即時另由前端 yext 卡片供應)
    for name, sid in [("S&P 500", "SP500"), ("那斯達克", "NASDAQCOM"), ("道瓊工業", "DJIA")]:
        try:
            r2 = fred_last2(sid)
            if r2:
                idx.append({"name": name, "val": r2[0], "chg": r2[1], "d": r2[2]})
                print(f"  {name} ← FRED:{sid}")
        except Exception as e:
            print(f"  [warn] 指數 FRED {sid}: {e}")
        time.sleep(0.3)
    if not any(i["name"] == "S&P 500" for i in idx):
        print("  [warn] FRED 未取得美股指數(FRED_API_KEY 未設定或 API 異常)")
    # r1134:FRED 整班抓不到(10/21 深夜起回非 JSON)→ 改讀 yext.json 的日線(FRED→Yahoo 備援,同一份資料)
    def _yext_last2(sym):
        try:
            with open("yext.json", encoding="utf-8") as f:
                d = ((json.load(f).get("series") or {}).get(sym) or {}).get("d") or {}
            c = [v for v in (d.get("c") or []) if v is not None]
            tt = [t for t, v in zip(d.get("t") or [], d.get("c") or []) if v is not None]
            ld = dt.datetime.utcfromtimestamp(tt[-1]).date().isoformat() if len(tt) == len(c) and tt else None
            if len(c) >= 2: return round(c[-1], 2), round(pct(c[-1], c[-2]), 2), ld
        except Exception:
            pass
        return None
    for name, sym in [("S&P 500", "^GSPC"), ("那斯達克", "^IXIC"), ("道瓊工業", "^DJI"), ("VIX 恐慌指數", "^VIX")]:
        old = next((i for i in idx if i["name"] == name), None)
        if old and old.get("d"):   # r1218:FRED 常慢 1~2 天;yext 比較新就換掉
            r2 = _yext_last2(sym)
            if r2 and r2[2] and r2[2] > old["d"]:
                old.update({"val": r2[0], "chg": r2[1], "d": r2[2]}); print(f"  {name} ← yext 較新({r2[2]})")
        if not any(i["name"] == name for i in idx):
            r2 = _yext_last2(sym)
            if r2:
                idx.append({"name": name, "val": r2[0], "chg": r2[1], "d": r2[2]}); print(f"  {name} ← yext.json 日線備援({r2[0]})")
    # r707:VIX 恐慌指數 + 美債 10Y-2Y 利差(FRED 官方;利差的 chg 為絕對變化)
    try:
        r2 = fred_last2("VIXCLS") if not any(i["name"] == "VIX 恐慌指數" for i in idx) else None
        if r2: idx.append({"name": "VIX 恐慌指數", "val": r2[0], "chg": r2[1]}); print(f"  VIX ← FRED({r2[0]})")
    except Exception as e:
        print(f"  [warn] VIX: {e}")
    try:
        key = os.environ.get("FRED_API_KEY", "").strip()
        if key:
            j = get_json("https://api.stlouisfed.org/fred/series/observations",
                         params={"series_id": "T10Y2Y", "api_key": key, "file_type": "json",
                                 "observation_start": (TODAY - dt.timedelta(days=25)).isoformat(),
                                 "observation_end": TODAY.isoformat()}, timeout=30)
            vs = [numf(o.get("value")) for o in (j or {}).get("observations", [])]
            vs = [v for v in vs if v is not None]
            if len(vs) >= 2:
                idx.append({"name": "美債10Y-2Y利差", "val": round(vs[-1], 2), "chg": round(vs[-1] - vs[-2], 2)})
                print(f"  10Y-2Y ← FRED({vs[-1]})")
    except Exception as e:
        print(f"  [warn] 10Y-2Y: {e}")
    # 費城半導體:FRED 無此系列 → Stooq 盡力而為(機房常被擋,失敗即略過)
    try:
        r = stooq_index("^sox")
        if r: idx.append({"name": "費城半導體", "val": r[0], "chg": r[1]})
    except Exception:
        pass
    fx = {}
    try:
        r = requests.get("https://open.er-api.com/v6/latest/USD", timeout=20).json()["rates"]
        fx = {"USDTWD": round(r["TWD"], 3), "JPYTWD": round(r["TWD"]/r["JPY"], 4),
              "EURTWD": round(r["TWD"]/r["EUR"], 3), "USDJPY": round(r["JPY"], 2)}
    except Exception as e:
        print(f"  [warn] 匯率: {e}")
    # 美元指數(Fed 廣義)← FRED DTWEXBGS 官方日線(前端卡片 fx.DXY 用)
    try:
        r2 = fred_last2("DTWEXBGS")
        if r2:
            fx["DXY"] = r2[0]
            print(f"  美元指數(Fed廣義) ← FRED DTWEXBGS({r2[0]})")
    except Exception as e:
        print(f"  [warn] 美元指數 DTWEXBGS: {e}")
    return {"idx": idx, "fx": fx}

def fetch_news(n=10):
    import xml.etree.ElementTree as ET, html as H
    url = ("https://news.google.com/rss/search?"
           "q=%E5%8F%B0%E8%82%A1%20OR%20%E5%8F%B0%E7%A9%8D%E9%9B%BB%20OR%20%E7%BE%8E%E8%82%A1%20OR%20%E8%81%AF%E6%BA%96%E6%9C%83"
           "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
    items = []
    try:
        root = ET.fromstring(requests.get(url, headers=UA, timeout=20).content)
        for it in root.iter("item"):
            title = H.unescape(it.findtext("title") or "")
            parts = title.rsplit(" - ", 1)
            items.append({"title": parts[0], "source": parts[1] if len(parts) > 1 else "",
                          "link": it.findtext("link") or "#",
                          "time": (it.findtext("pubDate") or "")[5:16]})
            if len(items) >= n: break
    except Exception as e:
        print(f"  [warn] 新聞: {e}")
    return items

# ═══════════════ 主流程 ═══════════════
UD_FULL = os.environ.get("UD_FULL", "1") != "0"     # r823:輕量輪(每段第 2 輪起)略過一天做一次就夠的重活
UD_WEEKEND = os.environ.get("UD_WEEKEND", "0") == "1" # r831:週末模式——做「不隨交易日變動」的重活:逐檔磨補(季報/現金流)、法說行事曆、除權息行事曆
_WD = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).weekday()
import time as _time
_T0 = [_time.time()]
_START_TAG = (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%m-%d %H:%M")
_LAP_PREV = [_time.time()]
def _lap(tag):
    now = _time.time(); print(f"  ⏱ {tag} {now - _T0[0]:.0f}s", flush=True); _T0[0] = now
    # r942:把各階段耗時也寫進 k/_progress.json(會隨 k/ 一起提交),不用看 Actions 紀錄也能知道慢在哪
    try:
        _p = json.load(open("k/_progress.json", encoding="utf-8")) if os.path.exists("k/_progress.json") else {}
        _d = (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%m-%d %H:%M")
        _p.setdefault("runs", []); 
        if not _p["runs"] or _p["runs"][-1].get("start") != _START_TAG: _p["runs"].append({"start": _START_TAG, "laps": []})
        _p["runs"][-1]["laps"].append([tag, round(now - _LAP_PREV[0]), _d]); _p["runs"] = _p["runs"][-12:]
        json.dump(_p, open("k/_progress.json", "w", encoding="utf-8"), ensure_ascii=False)
    except Exception: pass
    _LAP_PREV[0] = now


def main():
    print("① 讀取名單與既有 K 線 ..." + ("" if UD_FULL else "(輕量輪)"))
    comps = fetch_tw_companies() + add_us_etfs(fetch_us_companies())
    hist = load_hist()
    prev = load_prev()

    _lap("①名單/K線")
    print("② 更新價格(台股逐日累積 / 美股批次)...")
    update_tw_prices(hist, [c for c in comps if c["market"] == "TW"])
    update_us_prices(hist, [c for c in comps if c["market"] == "US"])
    save_hist(hist, comps)

    _lap("②價格")
    print("③ 官方彙總:營收 / 法人 / 大戶(台灣官方站可能封鎖海外IP,抓不到則以中性計分)...")
    rev_bulk = fetch_rev_bulk()
    chips, cmeta = load_chips()
    update_chip_hist(chips, cmeta)          # 法人逐日,累積至 65 個交易日
    try:
        backfill_otc_inst(chips, comps)     # r705:上櫃法人史專屬回補(來源修好後把過去 90 日磨回來)
    except Exception as e:
        print(f"  [warn] 上櫃法人回補: {e}")
    tdcc, tdcc_date = fetch_tdcc_bulk()
    append_tdcc(chips, tdcc, tdcc_date)     # 大戶逐週,保留 26 週
    seed_tdcc_history(chips)                # 由 tdcc.json 整段回灌大戶週歷史(分片歸零後可立即恢復)
    try:                                    # r1137:集保股東人數(hdn)改由 archive/tdcc_hist 每週同步——原本寫 hdn 的程式已不存在,全市場停在 8/14
        _nh = 0
        for _sid, _th in _tdh().items():
            if _sid in chips and _th.get("d") and _th.get("p"):
                chips[_sid]["hdn"] = [{"d": d_.replace("-", ""), "n": p_} for d_, p_ in zip(_th["d"][-8:], _th["p"][-8:]) if p_]
                _nh += 1
        print(f"  集保股東人數:同步 {_nh} 檔(最新週 {max((v['d'][-1] for v in _tdh().values() if v.get('d')), default='—')})")
    except Exception as _e:
        print(f"  [warn] 股東人數同步: {_e}")
    clean_rev(chips)                        # r1061:先清掉舊版標錯月份造成的重複
    append_rev(chips, rev_bulk)             # 營收逐月,保留 13 個月
    backfill_rev_months(chips)              # 營收歷史被清空時逐月回補(補齊後自動略過)
    if UD_WEEKEND: backfill_perstock(chips, comps, rev_n=800, q_n=800, cf_n=600)   # r831:週末大量磨補(季報/現金流每季才變)
    elif UD_FULL and _WD >= 5: backfill_perstock(chips, comps)                       # 假日排程班也做一點
    else:
        print("  平日:逐檔磨補交給週末(季報/現金流每季才變);財務體質每輪補 120 檔")
        try: backfill_perstock(chips, comps, rev_n=0, q_n=0, cf_n=120)      # r1136:財務體質(現金/借款/自由現金流)平日也磨
        except Exception as e: print(f"  [warn] 財務體質磨補: {e}")
    append_margins(chips, fetch_margin_bulk())  # 季度三率,保留 8 季(供三率三升)
    try:
        append_eps(chips, fetch_eps_bulk())     # r707:季 EPS 逐季累積(qe_d/qe,供本益比河流圖)
    except Exception as e:
        print(f"  [warn] 季EPS: {e}")
    inst = build_inst(chips)
    save_chips(chips, cmeta, comps)
    save_diag()                             # 回補嘗試全記錄 → c/diag.json;必須在 save_chips(內含孤兒清除)之後寫

    _lap("③籌碼/營收")
    print("④ 計算評分與訊號 ...")
    stocks, ok = [], 0
    _br = {"n": 0, "ma20": 0, "ma60": 0, "h60": 0, "l60": 0}   # r621 市場寬度:站上月/季線、創60日新高/新低家數
    for c in comps:
        bars = hist.get(c["id"])
        if (c.get("market") == "TW" and not c.get("etf")
                and bars and len(bars.get("o", [])) >= 61):
            try:
                _cl = [x[3] for x in bars["o"]]
                _px = _cl[-1]
                _br["n"] += 1
                if _px >= sum(_cl[-20:]) / 20: _br["ma20"] += 1
                if _px >= sum(_cl[-60:]) / 60: _br["ma60"] += 1
                if _px >= max(_cl[-60:]): _br["h60"] += 1
                if _px <= min(_cl[-60:]): _br["l60"] += 1
            except Exception:
                pass
        if bars and len(bars.get("o", [])) >= 2:
            try:
                d = score_stock(c, bars, rev_bulk, inst, tdcc, tdcc_date, prev, chips)
                if c["id"] in OFF_CHG and (not OFF_CHG_D.get(c["id"]) or OFF_CHG_D[c["id"]] == (bars.get("d") or [None])[-1]):   # 官方當日漲跌%優先(K棒缺口時仍正確);r1110:日期要跟 K 線最後一根同一天
                    d["chg"] = OFF_CHG[c["id"]]
                if c.get("etf"):                      # ETF 期間績效(價格報酬,%)
                    _cl=[x[3] for x in bars["o"]]; _ds=bars.get("d") or []
                    _last=_cl[-1]
                    _ret=lambda n:(round((_last/_cl[-n-1]-1)*100,2) if len(_cl)>n and _cl[-n-1] else None)
                    _pf={"w":_ret(5),"m":_ret(21),"q":_ret(63),"h":_ret(126)}
                    _yr=str(TODAY.year)
                    _i=next((i for i,dd in enumerate(_ds) if str(dd).startswith(_yr)),None)
                    if _i not in (None,0) and _cl[_i-1]:
                        _pf["y"]=round((_last/_cl[_i-1]-1)*100,2)
                    d["perf"]={k:v for k,v in _pf.items() if v is not None}
                ok += 1
            except Exception as e:
                print(f"  [error] {c['id']}: {e}")
                d = {"price": None, "chg": 0,
                     "f": {"score": 50, "kv": {"狀態": "計算失敗"}, "note": ""},
                     "c": {"score": 50, "kv": {}, "note": "", "raw": {}},
                     "t": {"score": 50, "kv": {}, "note": ""}}
        else:
            d = {"price": None, "chg": 0,
                 "f": {"score": 50, "kv": {"狀態": "資料暫缺"}, "note": "等下次更新"},
                 "c": {"score": 50, "kv": {}, "note": "", "raw": {}},
                 "t": {"score": 50, "kv": {}, "note": ""}}
        if c.get("etf"): d["etf"], d["sub"] = 1, c.get("sub", "std")
        d.update({"id": c["id"], "name": c["name"], "full": c["full"],
                  "market": c["market"], "ex": c["ex"], "sector": c["sector"]})
        # 營收三率三升:最新季毛利/營益/淨利率皆高於上一季,且營收成長(月YoY>0 或 季營收QoQ>0)
        me = chips.get(c["id"], {})
        fq = me.get("fq") or []
        if c["market"] == "TW" and len(fq) >= 2 and prev_q(fq[-1]) == fq[-2] and fq[-1] >= prev_q(latest_due_quarter()):   # r1137:兩季要相鄰、最新季不能過期
            g, o2, n2, qr = me["gm"], me["om"], me["nm"], me.get("qr") or []
            if g[-1] > g[-2] and o2[-1] > o2[-2] and n2[-1] > n2[-2]:
                _rv = latest_rev(c["id"], rev_bulk, chips)
                yoy = _rv[0] if _rv else None
                rev_ok = (yoy is not None and yoy > 0) or (
                    len(qr) >= 2 and qr[-1] and qr[-2] and qr[-1] > qr[-2])
                if rev_ok:
                    d["t3"] = {"q": fq[-1],
                               "gm": [g[-2], g[-1]], "om": [o2[-2], o2[-1]],
                               "nm": [n2[-2], n2[-1]], "ry": yoy}
        if c["id"] in THESIS: d["thesis"] = THESIS[c["id"]]
        stocks.append(d)

    _lap("④評分")
    print("⑤ 個股新聞(訊號股與評分前段班)...")
    try:
        if UD_FULL: fetch_stock_news(stocks)
        else: print("  輕量輪:沿用上一輪個股新聞")
    except Exception as e:
        print(f"  [warn] 個股新聞: {e}")
    _lap("⑤個股新聞")

    print("⑥ 市場總覽與新聞 ...")
    taipei = (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d")
    prev_all = {}
    try:
        with open("data.json", encoding="utf-8") as _f:
            prev_all = json.load(_f)
    except Exception:
        pass
    # ══ 第一階段:核心保底——評分/K線/總經先寫出,今日資料保證上線 ══
    if UD_FULL:
        _macro = fetch_macro()
        _news = fetch_news()
        # r1134:FRED/櫃買偶爾整班抓不到(10/21 23:02 起美股三指數、VIX、利差、美元指數全消失,盤勢解讀跟著失敗)
        #   → 這輪沒拿到的項目沿用上一輪的值,不讓卡片整排消失
        try:
            pm = prev_all.get("macro") or {}
            have = {i["name"] for i in _macro.get("idx") or []}
            keep = [i for i in (pm.get("idx") or []) if i.get("name") not in have]
            if keep:
                _macro["idx"] = (_macro.get("idx") or []) + keep
                print(f"  [warn] 總經指數本輪缺 {len(keep)} 項({'、'.join(i['name'] for i in keep)}),沿用上一輪")
            _seen, _u = set(), []
            for i in _macro.get("idx") or []:
                if i.get("name") in _seen: continue
                _seen.add(i.get("name")); _u.append(i)
            _macro["idx"] = _u
            for k, v in (pm.get("fx") or {}).items():
                _macro.setdefault("fx", {}).setdefault(k, v)
        except Exception as e:
            print(f"  [warn] 總經沿用: {e}")
    else:                                                     # r823:輕量輪沿用上一輪的總經與新聞
        _macro = prev_all.get("macro") or fetch_macro()
        _news = prev_all.get("news") or fetch_news()
    _lap("⑥總經/新聞")
    try:
        if UD_WEEKEND or not prev_all.get("divcal"):
            _divcal = fetch_div_calendar()          # r707:除權息行事曆(前端最愛提醒/關鍵價位列用);r831:週末抓,平日沿用
        else:
            _divcal = prev_all.get("divcal") or []; print("  平日:除權息行事曆沿用上一份")
    except Exception as e:
        print(f"  [warn] 除權息行事曆: {e}"); _divcal = []
    # r603 保底:今日掃價失敗的檔沿用前一日資料——股票永不因單日 Yahoo 限流而從股池消失
    try:
        prev_st = {x.get("id"): x for x in (prev_all.get("stocks") or []) if x.get("id")}
        have = {x.get("id") for x in stocks}
        carried = 0
        for pid, px in prev_st.items():
            if pid not in have:
                px["stale"] = 1
                stocks.append(px)
                carried += 1
        if carried:
            print(f"  🛟 保底:{carried} 檔今日掃價失敗,沿用前一日資料(標記 stale)")
        # r606 分數守門:今日評分退化成預設 50、但前一日有真分數 → 保留前一日評分(防止資料源單日故障洗掉好分數)
        kept = 0
        for x in stocks:
            pv = prev_st.get(x.get("id"))
            if not pv:
                continue
            for kk in ("t", "f", "c"):
                cur = (x.get(kk) or {}).get("score")
                old_s = (pv.get(kk) or {}).get("score")
                kvc = (x.get(kk) or {}).get("kv") or {}
                no_data = (not kvc) or all(str(v).strip() in ("—", "") for v in kvc.values())   # r1137:只有「真的沒資料」才沿用,真的 50 分(如金融業不評月營收)不再被昨天的分數蓋掉
                if cur == 50 and no_data and old_s not in (None, 50):
                    x[kk] = pv[kk]
                    kept += 1
        if kept:
            print(f"  🛟 分數守門:{kept} 項評分沿用前一日(今日資料源失敗)")
    except Exception as e:
        print(f"  [warn] 保底繼承: {e}")
    out = {"updated": taipei, "source": "live", "breadth": _br,
           "macro": _macro, "news": _news, "divcal": _divcal,
           "health": build_health(hist, chips, comps, {"divcal": _divcal, "pcr": None, "aip": True}),
           "stocks": stocks}
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"  ✅ 核心資料已寫出(第一階段保底):{len(stocks)} 檔")
    # ══ 第二階段:豐富化——任何一項爆掉都不影響核心 ══
    # 跨日繼承:昨天抓到的目標價/業務先搬過來,之後的抓取只是刷新/補洞
    try:
        _prev_by_id = {s.get("id"): s for s in (prev_all.get("stocks") or [])}
        _c_tp = _c_bz = 0
        for s in stocks:
            p = _prev_by_id.get(s["id"])
            if not p: continue
            if p.get("tp") and not s.get("tp"): s["tp"] = p["tp"]; _c_tp += 1
            if p.get("bz") and not s.get("bz"): s["bz"] = p["bz"]; _c_bz += 1
            if p.get("hold") and not s.get("hold"): s["hold"] = p["hold"]
            if p.get("act") and not s.get("act"): s["act"] = p["act"]   # 調倉觀察跨班次保留(同日晚班不得清空早班成果)
        print(f"  跨日繼承:目標價 {_c_tp} 檔、業務 {_c_bz} 檔")
    except Exception as e:
        print(f"  [warn] 繼承: {e}")
    try:
        try:
            _macro["hist"] = fetch_index_hist((prev_all.get("macro") or {}).get("hist"))   # r708:大盤 6 年月線史
        except Exception as e:
            print(f"  [warn] 大盤月線史: {e}")
        fut = fetch_taifex((prev_all.get("macro") or {}).get("fut"))
        if fut: _macro["fut"] = fut
        try:
            pcr = fetch_pcr()                   # r707:選擇權 P/C 未平倉比(官方開放資料)
            if pcr and _macro.get("fut"): _macro["fut"]["pcr"] = pcr
        except Exception as e:
            print(f"  [warn] PCR 跳過: {e}")
    except Exception as e:
        print(f"  [warn] 期貨籌碼跳過: {e}")
    try:
        fetch_credit_stocks(stocks)
        fetch_dividends(stocks)             # r621:年度股利+殖利率(健診「股利特徵」列)
        fetch_pledge(stocks)                # r622:董監質押比(>50% 進財務掃雷)
        append_credit(chips, stocks)        # 信用交易逐日累積進 c/*.json(供歷史圖回退)
        save_chips(chips, cmeta, comps)     # 補寫一次分片,把 cd/mf/mv/sb 帶進去
    except Exception as e:
        print(f"  [warn] 信用交易跳過: {e}")
    try:
        _macro["credit"] = fetch_credit_macro((prev_all.get("macro") or {}).get("credit"), stocks)
    except Exception as e:
        print(f"  [warn] 大盤融資跳過: {e}")
    # ── 估值:本益比/股價淨值比/EPS/預估本益比/同產業中位數 ──
    _indpe = {}
    try:
        peb = fetch_pe_bulk()
        from statistics import median
        sec_pe = {}
        for s in stocks:
            if s.get("market") != "TW": continue
            v = peb.get(s["id"])
            if not v: continue
            pe, pb = v
            s["pe"] = round(pe, 1)
            if pb: s["pb"] = round(pb, 2)
            if s.get("price") and pe > 0:
                eps = s["price"] / pe
                s["eps"] = round(eps, 2)
                rv = latest_rev(s["id"], rev_bulk, chips)
                g = max(-0.5, min(1.0, rv[0] / 100.0)) if (rv and rv[0] is not None) else 0.0
                if re.search(r"金融|保險|銀行|證券|金控", str(s.get("sector") or "")): g = None   # r1137:金融業不用月營收推預估本益比
                if g is not None and (1 + g) > 0.01:
                    s["fpe"] = round(s["price"] / (eps * (1 + g)), 1)   # 簡易預估:EPS×(1+營收YoY)
            if 0 < pe < 500:
                sec_pe.setdefault(s.get("sector") or "其他", []).append(pe)
        _indpe = {k: round(median(v), 1) for k, v in sec_pe.items() if len(v) >= 3}
        print(f"  估值:{sum(1 for s in stocks if s.get('pe'))} 檔本益比,{len(_indpe)} 個產業中位數")
    except Exception as e:
        print(f"  [warn] 估值資料跳過: {e}")
    try:
        cob = fetch_cobasic()
        for s in stocks:
            c = cob.get(s["id"])
            if c:
                s["co"] = {k: v for k, v in c.items() if v}
    except Exception as e:
        print(f"  [warn] 公司資料跳過: {e}")
    try:
        fetch_targets(stocks)
    except Exception as e:
        print(f"  [warn] 目標價/業務跳過: {e}")
    try:
        fetch_etf_holdings(stocks)
    except Exception as e:
        print(f"  [warn] ETF 成分跳過: {e}")
    try:
        fetch_disposal(stocks)
    except Exception as e:
        print(f"  [warn] 處置公告跳過: {e}")
    try:
        # 🛡 法說續存:data.json 每輪從零重建,來源端點偶發失敗會把全站法說歸零(2026-07-18 實際發生)
        # → 先自上一份 data.json 沿用既有 conf,再跑抓取;新資料照樣覆蓋、過期由 fetch_conf 清理
        _oldc = {}
        try:
            with open("data.json", encoding="utf-8") as _f:
                for _s in (json.load(_f).get("stocks") or []):
                    if _s.get("conf"):
                        _oldc[_s["id"]] = _s["conf"]
        except Exception:
            pass
        _nres = 0
        for _s in stocks:
            if not _s.get("conf") and _s["id"] in _oldc:
                _s["conf"] = _oldc[_s["id"]]
                _nres += 1
        print(f"  法說續存:自前檔沿用 {_nres} 檔(前檔共 {len(_oldc)} 檔)")
    except Exception as e:
        print(f"  [warn] 法說續存跳過: {e}")
    if UD_FULL:                                                 # r823:法說三件(行事曆/場次/簡報 PDF)只在全套輪抓,輕量輪沿用上一輪 conf
        if UD_WEEKEND or _WD >= 5:                              # r831:整年行事曆只在週末抓;平日只抓近 3 天新場次(fetch_conf)
            try:
                fetch_conf_calendar(stocks)
            except Exception as e:
                print(f"  [warn] 法說行事曆跳過: {e}")
        else:
            print("  平日:法說整年行事曆沿用週末版")
        try:
            fetch_conf(stocks)
        except Exception as e:
            print(f"  [warn] 法說會跳過: {e}")
        try:
            conf_enrich(stocks)
        except Exception as e:
            print(f"  [warn] 法說簡報跳過: {e}")
        _lap("⑥法說會")
    else:
        print("  輕量輪:法說會沿用上一輪")
    try:
        mark_leaders(stocks)
    except Exception as e:
        print(f"  [warn] 龍頭標記跳過: {e}")
    try:
        build_tdcc_trend(stocks)
    except Exception as e:
        print(f"  [warn] TDCC 趨勢跳過: {e}")
    try:
        _macro["futtab"] = build_fut_table()
    except Exception as e:
        print(f"  [warn] 期貨籌碼表跳過: {e}")
    try: split_fix(stocks)
    except Exception as e: print(f"  [warn] 分割換算: {e}")
    out = {"updated": taipei, "source": "live", "breadth": _br,
           "macro": _macro, "news": _news, "indpe": _indpe, "divcal": _divcal,
           "health": build_health(hist, chips, comps,
                                  {"divcal": _divcal, "pcr": (_macro.get("fut") or {}).get("pcr"),
                                   "aip": True, "div_last": (_divcal[0]["d"] if _divcal else None),
                                   "div_note": f"未來60天 {len(_divcal)} 筆"}),
           "stocks": stocks}
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    _lap("⑥寫出 data.json")
    sz = os.path.getsize("data.json") // 1024
    print(f"完成:{len(stocks)} 檔({ok} 檔有完整數據),data.json {sz}KB")

if __name__ == "__main__":
    main()
