"""Hype-Farmen melden (Stefan 02.12.2026): nur melden, nie automatisch einsteigen.

Anlass: ICE/USDC auf Uniswap V4 (Elysium) mit ~10.000-14.000 % APR aus Handelsgebuehren.
Solche Farmen kann der Bot selbst nicht messen (er misst Gauge-Belohnungen), deshalb
kommen die Daten hier von der oeffentlichen vfat-API (Stefans Entscheidung 02.12.2026:
vfat-Daten nur fuer diese Meldung; Messung und Handel des Bots bleiben ohne vfat).

Gemeldet wird ein Pool, wenn alles zutrifft:
  - APR laut vfat >= min_apr (Standard 5.000 %)
  - TVL >= min_tvl_usd, Umsatz 24 h >= min_volumen_24h_usd
  - Pool juenger als max_alter_tage
  - Kurs des Hype-Tokens: Anstieg 6 h >= min_anstieg_6h_prozent (DexScreener, sonst eigener
    Verlauf). Ist der Anstieg noch unbekannt, wird trotzdem gemeldet, aber so markiert.
    Faellt der Token in 6 h um mehr als max_fall_6h_prozent, wird nicht gemeldet.
Je Pool hoechstens eine Meldung in pause_h Stunden, je Lauf hoechstens max_meldungen.
"""
import html
import json
import time
import urllib.parse
import urllib.request

VFAT = "https://api.vfat.io/v4/yield-opportunities"
DEXSCREENER = "https://api.dexscreener.com/token-pairs/v1/{netz}/{token}"
STABIL = {"USDC", "USDT", "USDT0", "USDG", "USDC.E", "USDBC", "DAI", "USDE", "USDS", "USDH", "FDUSD", "USD1", "AUSD"}


def _json(url, timeout=30):
    req = urllib.request.Request(url, headers={"user-agent": "farmbot/1.0", "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _liste(antwort):
    """Eintraege aus der vfat-Antwort holen (Form der Antwort robust behandeln)."""
    if isinstance(antwort, list):
        return antwort
    for k in ("items", "data", "results", "opportunities"):
        v = antwort.get(k) if isinstance(antwort, dict) else None
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            innen = _liste(v)
            if innen:
                return innen
    return []


def _abfragen(chain_id, e):
    p = {"chainId": chain_id, "includeNonWhitelisted": "true", "minAPR": e["min_apr"],
         "minTVL": e["min_tvl_usd"] / 1000,  # vfat rechnet TVL-Filter in Tausend Dollar
         "minVolumeUsd1d": e["min_volumen_24h_usd"], "maxAgeDays": e["max_alter_tage"],
         "sortKey": "apr", "sortDirection": "desc", "pageSize": 50}
    return _liste(_json(VFAT + "?" + urllib.parse.urlencode(p)))


def _anstieg(netz, token, verlauf, preis, jetzt):
    """Kursaenderung 6 h in %: zuerst DexScreener, sonst eigener Verlauf. None = unbekannt."""
    if netz:
        try:
            paare = _json(DEXSCREENER.format(netz=netz, token=token), timeout=15)
            if isinstance(paare, dict):
                paare = paare.get("pairs") or []
            paare = [x for x in paare if (x.get("priceChange") or {}).get("h6") is not None]
            if paare:
                bestes = max(paare, key=lambda x: float((x.get("liquidity") or {}).get("usd") or 0))
                return float(bestes["priceChange"]["h6"]), "DexScreener"
        except Exception as ex:
            print("Hype: DexScreener", netz, token[:10], ex)
    alt = [(t, p) for t, p in verlauf.get(token, []) if 5.5 * 3600 <= jetzt - t <= 7 * 3600 and p]
    if alt and preis:
        return (preis / alt[0][1] - 1) * 100, "eigener Verlauf"
    return None, None


def _symbole(pool):
    return [(u.get("symbol") or "?", (u.get("address") or "").lower(), u.get("price") or u.get("referencePrice"))
            for u in pool.get("underlying") or []]


def laufen(e, cache, jetzt=None):
    """Ein Durchgang. Rueckgabe: (treffer, uebersicht) - treffer sind noch nicht als gemeldet markiert."""
    jetzt = jetzt or time.time()
    st = cache.setdefault("hype", {})
    gemeldet = st.setdefault("gemeldet", {})
    verlauf = st.setdefault("kurse", {})
    for pid in [k for k, t in gemeldet.items() if jetzt - t > 7 * 86400]:
        del gemeldet[pid]

    kandidaten, fehler = [], []
    for name, c in e["chains"].items():
        try:
            items = _abfragen(c["id"], e)
            print(f"Hype: {name} {len(items)} Pools ueber {e['min_apr']} %")
        except Exception as ex:
            fehler.append(f"{name}: {ex}")
            print("Hype: vfat", name, ex)
            continue
        for it in items:
            pool = it.get("pool") or {}
            opts = [o for o in it.get("options") or [] if not o.get("isKilled")]
            if not opts:
                continue
            o = max(opts, key=lambda x: float(x.get("apr") or 0))
            apr = float(o.get("apr") or 0)
            tvl = float(o.get("totalLiquidity") or pool.get("totalLiquidity") or 0)
            if apr < e["min_apr"] or apr > e.get("max_apr_plausibel", 10 ** 9) or tvl < e["min_tvl_usd"]:
                continue
            syms = _symbole(pool)
            stabil = [s for s in syms if s[0].upper() in STABIL]
            hype_tok = [s for s in syms if s[0].upper() not in STABIL]
            if e.get("stablecoin_pflicht") and not stabil:
                continue
            kandidaten.append({"chain": name, "netz": c.get("dexscreener"), "id": o["id"], "apr": apr, "tvl": tvl,
                               "vol24": pool.get("volumeUsd1d"), "fees24": o.get("feesUsd1d"),
                               "im_bereich": o.get("inRangeLiquidity"), "protokoll": (o.get("protocol") or {}).get("name"),
                               "gebuehr": pool.get("currentFee"), "erstellt": pool.get("createdAt"),
                               "paar": "/".join(s[0] for s in syms), "stabil": bool(stabil), "hype": hype_tok})

    # eigenen Kursverlauf fuehren (fuer Token ohne DexScreener-Daten)
    for k in kandidaten:
        for sym, adr, preis in k["hype"]:
            if adr and preis:
                v = verlauf.setdefault(adr, [])
                if not v or jetzt - v[-1][0] > 600:
                    v.append([int(jetzt), float(preis)])
    for adr in list(verlauf):
        verlauf[adr] = [x for x in verlauf[adr] if jetzt - x[0] < 8 * 3600]
        if not verlauf[adr]:
            del verlauf[adr]

    treffer = []
    for k in sorted(kandidaten, key=lambda x: -x["apr"]):
        zuletzt = gemeldet.get(k["id"], 0)
        if zuletzt >= e.get("neu_melden_ab", 0) and jetzt - zuletzt < e["pause_h"] * 3600:
            continue  # (neu_melden_ab: aeltere Meldungen ohne Knopf einmal neu schicken)
        aenderung, quelle = None, None
        if k["hype"]:
            sym, adr, preis = k["hype"][0]
            aenderung, quelle = _anstieg(k["netz"], adr, verlauf, float(preis) if preis else None, jetzt)
        if aenderung is not None:
            if aenderung < -e["max_fall_6h_prozent"]:
                continue
            if aenderung < e["min_anstieg_6h_prozent"]:
                continue
        k["anstieg_6h"], k["anstieg_quelle"] = aenderung, quelle
        treffer.append(k)
        if len(treffer) >= e["max_meldungen"]:
            break

    uebersicht = {"stand": time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime(jetzt)), "fehler": fehler,
                  "kandidaten": sorted(kandidaten, key=lambda x: -x["apr"])[:40],
                  "gemeldet_jetzt": [t["id"] for t in treffer]}
    return treffer, uebersicht


def als_gemeldet(cache, treffer, jetzt=None):
    g = cache.setdefault("hype", {}).setdefault("gemeldet", {})
    for t in treffer:
        g[t["id"]] = int(jetzt or time.time())


def _zahl(x):
    return f"{x:,.0f}".replace(",", ".")


def nachricht(treffer, mit_knopf=False):
    z = ["🔥 <b>Hype-Farm</b>" + ("" if mit_knopf else " (nur Meldung, der Bot steigt nicht ein)")]
    for t in treffer:
        link = "https://vfat.io/farm?farmId=" + urllib.parse.quote(t["id"], safe="")
        gebuehr = f", Gebühr {t['gebuehr'] / 10000:g} %" if isinstance(t.get("gebuehr"), (int, float)) else ""
        if t.get("anstieg_6h") is None:
            anstieg = "Kurs 6 h: noch unbekannt"
        else:
            anstieg = f"Kurs 6 h: {t['anstieg_6h']:+.1f} %"
        alter = ""
        if t.get("erstellt"):
            try:
                ts = time.mktime(time.strptime(t["erstellt"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                alter = f", Pool {max(0, (time.time() - ts) / 3600):.0f} h alt"
            except Exception:
                pass
        z.append(f"\n<b>{html.escape(t['paar'])}</b> · {html.escape(t['chain'])} · {html.escape(t.get('protokoll') or '?')}{gebuehr}")
        z.append(f"APR ca. {_zahl(t['apr'])} % (aus Gebühren, nur solange im Bereich) · TVL {_zahl(t['tvl'])} $"
                 + (f" · Umsatz 24 h {_zahl(t['vol24'])} $" if t.get("vol24") else "") + alter)
        z.append(anstieg + ("" if t["stabil"] else " · ⚠️ kein Stablecoin im Paar"))
        z.append(f'<a href="{link}">➕ vfat</a>')
    return "\n".join(z)
