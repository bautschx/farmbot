"""Positionen, die Stefan selbst angelegt hat (Stefan 07.12.2026).

Anlass: Stefan ist am 07.12.2026 von Hand (vfat, Sickle 0x523491f7... der Bot-Wallet) in ICE/USDC auf
Elysium (Uniswap V4, ca. 9.900 % APR) eingestiegen. Der Bot sah das nicht, hielt die Wallet fuer leer und
fragte laufend, ob er irgendwo einsteigen soll, sogar in genau diese Farm.

Was dieses Modul macht:
 - holt bei jedem Lauf die Farm-Positionen der Adressen aus hand_position.adressen ueber die oeffentliche
   vfat-API (/v4/farm-balances). Das sind die Sickle-Positionen, die Stefan ueber vfat anlegt; der Bot
   selbst arbeitet weiter direkt an den Vertraegen.
 - meldet eine neu erkannte Position einmal per Telegram.
 - lohnt(): ein Vorschlag geht nur noch raus, wenn ein Umstieg nach Kosten (Gas, Tausch, Bruecke) in
   vergleich_stunden deutlich mehr bringt als die aktuelle Position (mindest_faktor und mindest_mehr_usd).
   Ausnahmen: die aktuelle Position ist aus dem Bereich (bringt dann nichts) oder ihr Token faellt stark
   (ausnahme_fall_6h_prozent / ausnahme_fall_24h_prozent).
"""
import json
import time
import urllib.parse
import urllib.request

VFAT = "https://api.vfat.io/v4/farm-balances"
STABIL = {"USDC", "USDT", "USDT0", "USDG", "USDC.E", "USDBC", "DAI", "USDE", "USDS", "USDH", "FDUSD", "USD1", "AUSD"}
CHAIN_NAMEN = {8453: "Base", 4663: "Robinhood", 99901: "Elysium", 999: "HyperEVM", 42161: "Arbitrum",
               10: "OP Mainnet", 56: "BNB Chain", 43114: "Avalanche"}


def _abrufen(adressen):
    url = VFAT + "?" + urllib.parse.urlencode({"addresses": ",".join(adressen), "includeNonWhitelisted": "true"})
    req = urllib.request.Request(url, headers={"user-agent": "farmbot/1.0", "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read())
    if isinstance(d, dict):
        d = d.get("farms") or d.get("data") or []
    return d if isinstance(d, list) else []


def _f(x, standard=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return standard


def _kurs_aenderung(verlauf, stunden):
    """Aenderung in % ueber die letzten `stunden` aus priceHistory24h (stuendlich). None = unbekannt."""
    punkte = [_f(p.get("price")) for p in verlauf or [] if _f(p.get("price")) > 0]
    if len(punkte) < 2:
        return None
    alt = punkte[max(0, len(punkte) - 1 - stunden)]
    return (punkte[-1] / alt - 1) * 100


def auswerten(eintrag):
    """Einen Eintrag aus /v4/farm-balances in die Form bringen, mit der der Bot rechnet."""
    farm = eintrag.get("farm") or {}
    pool = farm.get("pool") or {}
    nft = eintrag.get("nft") or {}
    unter = eintrag.get("underlying") or []
    wert = sum(_f(u.get("balance")) * _f(u.get("price") or u.get("referencePrice")) for u in unter)
    # Token ohne Kurs (bei vfat nicht gelistet, z. B. CALYPSO, HERMES, GEN): Wert unvollstaendig
    preis_fehlt = any(_f(u.get("balance")) > 0 and not _f(u.get("price") or u.get("referencePrice")) for u in unter)
    if not wert:
        wert = _f(eintrag.get("price")) * _f(eintrag.get("balance"), 1)
    syms = [u.get("symbol") or "?" for u in unter]
    tick = eintrag.get("tick", pool.get("tick"))
    im_bereich = None
    if nft.get("tickLow") is not None and nft.get("tickUp") is not None and tick is not None:
        im_bereich = int(nft["tickLow"]) <= int(tick) < int(nft["tickUp"])
    # Hype-Token = erster Token, der kein Stablecoin ist; Kursverlauf kommt mit (stuendlich, 24 h)
    tok = None
    for u in pool.get("underlying") or []:
        if (u.get("symbol") or "").upper() not in STABIL:
            tok = u
            break
    snap = farm.get("snapshot") or {}
    chain_id = int(eintrag.get("chainId") or 0)
    pool_id = (eintrag.get("poolId") or pool.get("poolId") or "").lower()
    gebuehr = eintrag.get("currentFee", eintrag.get("fee"))
    return {
        "id": (eintrag.get("position") or {}).get("id") or f"{chain_id}:{eintrag.get('address')}:{nft.get('id')}",
        "chain_id": chain_id,
        "chain": CHAIN_NAMEN.get(chain_id, str(chain_id)),
        "paar": "/".join(syms),
        "protokoll": (eintrag.get("protocol") or farm.get("protocol") or {}).get("name"),
        "pool": (eintrag.get("address") or "").lower(),
        "pool_id": pool_id,
        "nft": nft.get("id"),
        "farm": (eintrag.get("farmAddress") or eintrag.get("address") or "").lower(),
        "nft_manager": (eintrag.get("nftManagerAddress") or nft.get("managerAddress") or "").lower() or None,
        "token_kurs": _f((tok or {}).get("price") or (tok or {}).get("referencePrice")) or None,
        "sickle": eintrag.get("sickleAddress"),
        "wert_usd": round(wert, 2),
        "apr": _f(snap.get("apr")) or None,
        "im_bereich": im_bereich,
        "gebuehr_prozent": _f(gebuehr) / 10000 if gebuehr is not None else None,
        "token": tok.get("symbol") if tok else None,
        "token_6h": _kurs_aenderung((tok or {}).get("priceHistory24h"), 6),
        "token_24h": _kurs_aenderung((tok or {}).get("priceHistory24h"), 24),
        "preis_fehlt": preis_fehlt,
        "liquiditaet": str(nft.get("liquidity") or ""),
        "vfat_link": None if not pool_id else "https://vfat.io/farm?farmId=" + urllib.parse.quote(
            f"{chain_id}:{eintrag.get('address')}:{eintrag.get('address')}:poolId={pool_id}:poolIndex=", safe=""),
    }


def laden(cfg, cache, jetzt=None):
    """Aktuelle Hand-Positionen (Liste, groesste zuerst). Bei einem Fehler der API gilt der letzte Stand
    bis zu cfg['merken_stunden'] weiter, damit ein kurzer Ausfall nicht sofort wieder Fragen ausloest."""
    jetzt = jetzt or time.time()
    st = cache.setdefault("hand_position", {})
    try:
        roh = _abrufen(cfg["adressen"])
        alt = {p["id"]: p for p in st.get("positionen") or []}
        liste = []
        for p in (auswerten(x) for x in roh):
            if p["liquiditaet"] == "0":
                continue  # Position leer (geschlossen, NFT noch da)
            vorher = alt.get(p["id"])
            if p["preis_fehlt"] and vorher:
                # 16.12.2026: Wert sprang je nach vfat-Kurs zwischen 6 und 72 $, die Farm fiel dabei unter
                # min_wert_usd und verschwand. Ohne vollstaendigen Kurs gilt der hoehere bekannte Wert.
                p["wert_usd"] = max(p["wert_usd"], vorher["wert_usd"])
            if p["wert_usd"] >= cfg.get("min_wert_usd", 5) or p["preis_fehlt"]:
                liste.append(p)
        # Kurz fehlende Positionen behalten: vfat liefert eine Farm manchmal einen Lauf lang nicht
        # (11.-16.12.2026 rund 70-mal). Erst nach fehlt_laeufe Laeufen in Folge gilt sie als geschlossen.
        fehlt = st.setdefault("fehlt", {})
        da = {p["id"] for p in liste}
        for pid in list(fehlt):
            if pid in da or pid not in alt:
                fehlt.pop(pid, None)
        for pid, p in alt.items():
            if pid in da:
                continue
            fehlt[pid] = fehlt.get(pid, 0) + 1
            if fehlt[pid] < cfg.get("fehlt_laeufe", 3):
                liste.append({**p, "veraltet": True})
            else:
                fehlt.pop(pid, None)
        liste.sort(key=lambda p: -p["wert_usd"])
        st["positionen"], st["zeit"] = liste, int(jetzt)
        st.pop("fehler", None)
        return liste
    except Exception as ex:
        print("Hand-Position: vfat", ex)
        st["fehler"] = str(ex)[:200]
        if jetzt - st.get("zeit", 0) < cfg.get("merken_stunden", 3) * 3600:
            return st.get("positionen") or []
        return []


def neue_melden(positionen, cache):
    """Text fuer neu erkannte Positionen (je Position einmal), sonst None."""
    st = cache.setdefault("hand_position", {})
    jetzt = int(time.time())
    g = st.get("gemeldet")
    if not isinstance(g, dict):  # alte Form: Liste von ids
        g = {i: jetzt for i in g or []}
    neu = [p for p in positions_neu(positionen, g)]
    for p in positionen:
        g[p["id"]] = jetzt
    # eine Position gilt erst nach 24 h Abwesenheit als vergessen (vorher kam "Deine Farm erkannt" nach
    # jedem kurzen Aussetzer der vfat-Daten erneut)
    st["gemeldet"] = {i: t for i, t in g.items() if jetzt - t < 24 * 3600}
    if not neu:
        return None
    z = ["👀 <b>Deine Farm erkannt</b>"]
    for p in neu:
        apr = f", APR ca. {_zahl(p['apr'])} %" if p.get("apr") else ""
        bereich = "" if p.get("im_bereich") is None else (" · im Bereich" if p["im_bereich"] else " · ⚠️ aus dem Bereich")
        z.append(f"<b>{p['paar']}</b> · {p['chain']} · {p.get('protokoll') or '?'}: ca. {_zahl(p['wert_usd'])} ${apr}{bereich}"
                 + (f'\n<a href="{p["vfat_link"]}">vfat</a>' if p.get("vfat_link") else ""))
    z.append("\nAb jetzt schlage ich eine andere Farm nur noch vor, wenn sich der Umstieg nach Kosten "
             "(Gas, Tausch, Brücke) deutlich lohnt, oder wenn der Token deiner Farm stark fällt.")
    return "\n".join(z)


def positions_neu(positionen, gemeldet):
    return [p for p in positionen if p["id"] not in gemeldet]


def _zahl(x):
    return f"{x:,.0f}".replace(",", ".")


def _geld(x):
    return f"{x:.2f}".replace(".", ",")


def ausnahme(p, cfg):
    """Grund, warum Vorschlaege trotz guter Position erlaubt sind, sonst None."""
    if p.get("im_bereich") is False:
        return f"deine Farm {p['paar']} ist aus dem Bereich und bringt gerade nichts"
    if p.get("token_6h") is not None and p["token_6h"] <= -cfg.get("ausnahme_fall_6h_prozent", 15):
        return f"{p['token']} aus deiner Farm ist in 6 h um {abs(p['token_6h']):.0f} % gefallen"
    if p.get("token_24h") is not None and p["token_24h"] <= -cfg.get("ausnahme_fall_24h_prozent", 30):
        return f"{p['token']} aus deiner Farm ist in 24 h um {abs(p['token_24h']):.0f} % gefallen"
    return None


def kosten_usd(p, chain_neu, gebuehr_neu_prozent, cfg):
    """Geschaetzte Kosten eines Umstiegs in Dollar: raus (Gas + halbe Position tauschen), ggf. Bruecke,
    rein (Gas + halbe Position tauschen). Tausch = Poolgebuehr + Schlupf."""
    e = p["wert_usd"]
    gas = cfg.get("gas_usd", {})
    schlupf = cfg.get("schlupf_prozent", 0.5)
    raus = gas.get(p["chain"], gas.get("standard", 0.1)) + e * 0.5 * ((p.get("gebuehr_prozent") or 0.3) + schlupf) / 100
    bruecke = 0.0 if chain_neu == p["chain"] else e * cfg.get("bruecke_prozent", 0.5) / 100 + gas.get("standard", 0.1)
    rein = gas.get(chain_neu, gas.get("standard", 0.1)) + e * 0.5 * ((gebuehr_neu_prozent if gebuehr_neu_prozent is not None else 0.3) + schlupf) / 100
    return raus + bruecke + rein


def lohnt(positionen, apr_neu, chain_neu, gebuehr_neu_prozent, cfg, pool_neu=None):
    """(ja/nein, Begruendung). Ohne Hand-Position immer ja."""
    if not positionen:
        return True, None
    p = positionen[0]  # die groesste Position zaehlt
    eigen = p.get("pool_id") or p.get("pool")  # Uniswap V4: alle Pools haben dieselbe Adresse, also poolId
    if pool_neu and eigen and pool_neu.lower() == eigen:
        return False, "das ist deine aktuelle Farm"
    grund = ausnahme(p, cfg)
    if grund:
        return True, grund
    h = cfg.get("vergleich_stunden", 24)
    e = p["wert_usd"]
    alt = e * (p.get("apr") or 0) / 100 * h / 8760
    k = kosten_usd(p, chain_neu, gebuehr_neu_prozent, cfg)
    neu = e * (apr_neu or 0) / 100 * h / 8760 - k
    ok = neu >= alt * cfg.get("mindest_faktor", 1.5) and neu - alt >= cfg.get("mindest_mehr_usd", 1)
    text = (f"bringt in {h} h ca. {_geld(neu)} $ statt {_geld(alt)} $ mit deiner Farm {p['paar']} "
            f"(Umstiegskosten von {_geld(k)} $ schon abgezogen)")
    return ok, text
