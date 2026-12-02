"""Hype-Farmen per Knopf (Stefan 02.12.2026).

Ablauf:
 - Die Hype-Meldung (hype.py) prueft jede Elysium-Farm am Vertrag (v4.py): PoolKey lesbar, kein Hook,
   Paar mit USDC oder nativem HYPE, Hin- und Rueckweg im Pool ohne grossen Verlust. Nur solche Farmen
   bekommen einen Knopf "Einsteigen"; der Bot nennt dazu seine Empfehlung.
 - Nach "Ja" (Freigabe 1 h): normale Farm verlassen (ganzer Topf, Stefan 02.12.), ETH per Relay nach
   Elysium (USDC oder HYPE), im Pool den Anteil des Hype-Tokens tauschen, Position +-15 % anlegen.
 - Raus ohne Rueckfrage (Stefan 02.12.): Kurs aus dem Bereich, Token seit Einstieg -15 %, APR unter
   2.000 %, spaetestens nach 24 h (Testrunde: 1 h). Dann alles zurueck in die Basis-Waehrung und per
   Relay als ETH nach Base; danach handelt der Bot wieder nach den normalen Regeln.
 - Testrunde: Die erste Hype-Position ueberhaupt laeuft mit test_einsatz_usd (Stefans Regel
   "5 $ / 1 h je neuer Chain/Art").
Zustand in docs/data/bot_wallet.json unter "hype".
"""
import json
import time
import urllib.parse
import urllib.request

import v4
from rpc import Chain

NULL = v4.NULL
ELY = "Elysium"


def _relay_quote(von_id, nach_id, von_cur, nach_cur, menge, bot):
    body = {"user": bot, "recipient": bot, "originChainId": von_id, "destinationChainId": nach_id,
            "originCurrency": von_cur, "destinationCurrency": nach_cur, "amount": str(int(menge)),
            "tradeType": "EXACT_INPUT"}
    req = urllib.request.Request("https://api.relay.link/quote", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json", "user-agent": "farmbot"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read())


def _usd(q, seite):
    try:
        return float(((q.get("details") or {}).get(seite) or {}).get("amountUsd") or 0)
    except Exception:
        return 0.0


def _ziele(q):
    out = []
    for st in q.get("steps", []):
        for it in st.get("items", []):
            d = it.get("data") or {}
            roh = d.get("data") or ""
            out.append({"chain": d.get("chainId"), "to": (d.get("to") or "").lower(), "art": st.get("id"),
                        "anfang": roh[:10], "spender": ("0x" + roh[34:74]).lower() if roh[:10] == "0x095ea7b3" else None})
    return out


def relay(w_von, w_nach, von_cur, nach_cur, menge, erlaubt, max_verlust_prozent, was):
    """Relay-Tausch/Bruecke ausfuehren. Prueft Ziele (bekannte Relay-Vertraege, bei ERC20 nur approve an diese)
    und Verlust in Dollar. Wartet auf den Eingang. Gibt (usd_rein, usd_raus, menge_raus) zurueck."""
    q = _relay_quote(w_von.chain.chain_id, w_nach.chain.chain_id, von_cur, nach_cur, menge, w_von.adr)
    rein, raus = _usd(q, "currencyIn"), _usd(q, "currencyOut")
    if rein <= 0 or raus < rein * (1 - max_verlust_prozent / 100):
        raise RuntimeError(f"{was}: Relay zu teuer ({rein:.2f} $ rein, {raus:.2f} $ raus)")
    erlaubt = {a.lower() for a in erlaubt}
    for z in _ziele(q):
        if int(z["chain"] or w_von.chain.chain_id) != w_von.chain.chain_id:
            raise RuntimeError(f"{was}: Relay will auf einer anderen Chain senden")
        ok = z["to"] in erlaubt or (von_cur != NULL and z["to"] == von_cur.lower() and z["anfang"] == "0x095ea7b3")
        if not ok:
            raise RuntimeError(f"{was}: unbekanntes Relay-Ziel {z['to']} (erst prüfen, dann in config hype_handel.relay_ziele)")
    menge_raus = int(((q.get("details") or {}).get("currencyOut") or {}).get("amount") or 0)
    vorher = v4.bestand(w_nach, nach_cur)
    for st in q.get("steps", []):
        for it in st.get("items", []):
            d = it.get("data") or {}
            if (d.get("data") or "")[:10] == "0x095ea7b3" and d.get("to", "").lower() == von_cur.lower():
                spender = "0x" + d["data"][34:74]
                if spender.lower() not in erlaubt:
                    raise RuntimeError(f"{was}: Freigabe an unbekannte Adresse {spender}")
            w_von.senden(d["to"], d.get("data", "0x"), wert=int(d.get("value") or 0), was=was)
    for _ in range(40):
        time.sleep(3)
        if v4.bestand(w_nach, nach_cur) - vorher >= menge_raus * 0.98:
            return rein, raus, menge_raus
    raise RuntimeError(f"{was}: noch nicht angekommen (nächster Lauf macht weiter)")


def _opt_pool_id(opt_id):
    t = opt_id.split("poolId=")
    return t[1].split(":")[0] if len(t) > 1 else None


def pruefen(konfig, treffer):
    """Fuer jede Hype-Farm: kann der Bot dort selbst einsteigen? Ergaenzt t['handel'] = {ok, grund, ...}."""
    hc = konfig.get("hype_handel") or {}
    if not hc.get("aktiv"):
        return
    ch = None
    for t in treffer:
        if t["chain"] != ELY:
            t["handel"] = {"ok": False, "grund": f"Einstieg nur auf Elysium möglich (nicht {t['chain']})"}
            continue
        pid = _opt_pool_id(t["id"])
        if not pid or (t.get("protokoll") or "") != "Uniswap V4":
            t["handel"] = {"ok": False, "grund": f"nur Uniswap V4 ({t.get('protokoll')})"}
            continue
        try:
            ch = ch or Chain(ELY, hc["rpc"], hc["chain_id"])
            a = v4.ADR[ELY]
            key = v4.poolkey_lesen(ch, a, pid)
            if not key:
                t["handel"] = {"ok": False, "grund": "Pool-Daten am Vertrag nicht lesbar"}
                continue
            if key[4] != NULL:
                t["handel"] = {"ok": False, "grund": "Pool hat einen Hook (Sonderlogik), zu riskant"}
                continue
            basis = hc["usdc"] if hc["usdc"] in key[:2] else (NULL if NULL in key[:2] else None)
            if not basis:
                t["handel"] = {"ok": False, "grund": "Paar ohne USDC oder HYPE"}
                continue
            s0 = v4.slot0(ch, a, pid)
            # Hin- und Rueckweg im Pool mit ca. 10 $ pruefen (erkennt kaputte oder sehr duenne Pools)
            menge = 10 * 10 ** 6 if basis == hc["usdc"] else int(10 / hc.get("hype_usd_schaetzung", 40) * 1e18)
            basis_ist_0 = key[0] == basis
            x = v4.quote(ch, a, key, basis_ist_0, menge)
            zurueck = v4.quote(ch, a, key, not basis_ist_0, x)
            verlust = 100 * (1 - zurueck / menge)
            grenze = 2 * key[2] / 1e4 + hc.get("max_rundweg_extra_prozent", 3)
            if verlust > grenze:
                t["handel"] = {"ok": False, "grund": f"Hin und zurück kostet {verlust:.1f} % (zu dünn)"}
                continue
            if not hc.get("relay_ziele"):
                t["handel"] = {"ok": False, "grund": f"Rückweg von Elysium noch nicht geprüft (Pool sonst ok, "
                                                     f"Hin und zurück {verlust:.1f} %)"}
                continue
            t["handel"] = {"ok": True, "pool_id": pid, "key": list(key), "basis": basis, "tick": s0["tick"],
                           "rundweg_prozent": round(verlust, 2)}
        except Exception as ex:
            t["handel"] = {"ok": False, "grund": f"Prüfung fehlgeschlagen: {str(ex)[:80]}"}


def empfehlung(treffer):
    """Beste ausfuehrbare Farm: steigender Token zuerst, dann hoechste APR."""
    ok = [t for t in treffer if (t.get("handel") or {}).get("ok")]
    if not ok:
        return None
    steigend = [t for t in ok if (t.get("anstieg_6h") or 0) >= 0 and t.get("anstieg_6h") is not None]
    return max(steigend or ok, key=lambda t: (t.get("stabil", False), t["apr"]))


def fragen_senden(treffer, nachricht_text, cache, api, chat):
    """Meldung mit Knoepfen. Gibt True zurueck, wenn Telegram sie angenommen hat."""
    beste = empfehlung(treffer)
    zeilen = [nachricht_text]
    knoepfe = []
    rf = cache.setdefault("rueckfrage", {})
    offen = rf.setdefault("offen", {})
    jetzt = time.time()
    for t in treffer:
        h = t.get("handel") or {}
        if not h.get("ok"):
            zeilen.append(f"• {t['paar']}: kein Einstieg per Knopf ({h.get('grund', 'nicht geprüft')})")
            continue
        k = "h" + v4.keccak(text=t["id"]).hex()[:10]
        offen[k] = {"paar": t["paar"], "apr": round(t["apr"]), "stunden": 1, "bis": jetzt + 3600,
                    "hype": {"id": t["id"], "paar": t["paar"], "pool_id": h["pool_id"], "key": h["key"],
                             "basis": h["basis"], "apr": round(t["apr"])}}
        knoepfe.append([{"text": ("⭐ " if t is beste else "✅ ") + f"Einsteigen: {t['paar']}"[:60],
                         "callback_data": f"ja|{k}"}])
    if beste:
        apr_txt = f"{round(beste['apr']):,}".replace(",", ".")
        teile = ([f"Token {beste['anstieg_6h']:+.0f} % in 6 h"] if beste.get("anstieg_6h") is not None else []) + \
            [f"{apr_txt} % APR", f"Hin und zurück im Pool {beste['handel']['rundweg_prozent']:.1f} %".replace(".", ",")]
        zeilen.append(f"\n⭐ <b>Meine Empfehlung: {beste['paar']}</b> ({', '.join(teile)})")
        zeilen.append("Mit „Einsteigen“ verlässt der Bot die normale Farm und geht mit dem ganzen Topf hinein (±15 %). "
                      "Raus ohne Rückfrage: Kurs aus dem Bereich, Token −15 %, APR unter 2.000 % oder nach 24 h. "
                      "Knopf gilt 1 Stunde.")
        knoepfe.append([{"text": "❌ Keine", "callback_data": "nein|hx"}])
    daten = {"chat_id": chat, "text": "\n".join(zeilen), "parse_mode": "HTML", "disable_web_page_preview": True}
    if knoepfe and beste:
        daten["reply_markup"] = {"inline_keyboard": knoepfe}
    r = api("sendMessage", daten)
    return bool(r and r.get("ok"))


# ---------------- Ausfuehrung ----------------

def aktiv(wz, echt_zustand):
    return bool(wz.get("hype")) or bool(echt_zustand.get("hype_freigabe"))


def _vfat_apr(opt_id):
    try:
        url = "https://api.vfat.io/v4/yield-opportunities?" + urllib.parse.urlencode(
            {"id": opt_id, "includeNonWhitelisted": "true"})
        req = urllib.request.Request(url, headers={"user-agent": "farmbot/1.0", "accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read())
        import hype
        for it in hype._liste(d) or ([d.get("data")] if isinstance(d, dict) and isinstance(d.get("data"), dict) else []):
            for o in it.get("options") or []:
                if o.get("id") == opt_id:
                    return float(o.get("apr") or 0)
    except Exception as ex:
        print("Hype: vfat APR", ex)
    return None


def _preis_x(key, basis, sqrtp, dez0, dez1):
    """Kurs des Hype-Tokens in Basis-Waehrung."""
    p = (sqrtp / v4.Q96) ** 2 * 10 ** (dez0 - dez1)  # currency1 je currency0
    return p if key[1] == basis else 1 / p


def schritt(konfig, echt_zustand, wz, schluessel, cache):
    """Bringt die Hype-Position einen Schritt weiter. Gibt Telegram-Meldungen zurueck."""
    import ausfuehrung
    hc = konfig["hype_handel"]
    e = konfig["echt"]
    a = v4.ADR[ELY]
    m = []
    log = wz.setdefault("protokoll", [])
    jetzt = time.time()

    fg = echt_zustand.pop("hype_freigabe", None)
    if fg and not wz.get("hype"):
        if fg.get("bis", 0) < jetzt:
            m.append(f"⏰ Hype-Freigabe für {fg['paar']} abgelaufen, nicht eingestiegen.")
        else:
            test = "Elysium-V4" not in set(wz.get("getestet", []))
            wz["hype"] = {**fg, "phase": "ausstieg_normal", "seit": int(jetzt), "test": test}
            m.append(f"🔥 Hype-Einstieg {fg['paar']} gestartet" + (" (Testrunde 5 $, 1 h)" if test else "")
                     + ". Erst raus aus der normalen Farm, dann Brücke nach Elysium.")
    h = wz.get("hype")
    if not h:
        return m

    def w_ely():
        return ausfuehrung.Wallet(Chain(ELY, hc["rpc"], hc["chain_id"]), schluessel, log, hc["whype"], hc["usdc"])

    def w_heim(name):
        ch, weth, usd = ausfuehrung._kette(konfig, name)
        return ausfuehrung.Wallet(ch, schluessel, log, weth, usd)

    key = tuple(h["key"])
    basis = h["basis"]
    try:
        if h["phase"] == "ausstieg_normal":
            if wz.get("position"):
                return m  # die normale Ausfuehrung steigt in diesem Lauf aus
            h["phase"] = "bruecke_hin"

        if h["phase"] == "bruecke_hin":
            heime = [(name, w_heim(name)) for name in ("Base", "Robinhood")]
            name, wh = max(heime, key=lambda x: x[1].eth())
            q = _relay_quote(wh.chain.chain_id, hc["chain_id"], NULL, NULL, 10 ** 15, wh.adr)
            eth_usd = _usd(q, "currencyIn") / 0.001
            reserve = int((e.get("reserve_andere_chain_usd", 1) + 0.5) / eth_usd * 1e18)
            frei = wh.eth() - reserve
            if h["test"]:
                frei = min(frei, int(e.get("test_einsatz_usd", 5) / eth_usd * 1e18))
            if frei <= 0:
                raise RuntimeError(f"zu wenig ETH auf {name}")
            we = w_ely()
            gas_eth = int(hc["gas_reserve_usd"] / eth_usd * 1e18)
            erlaubt = e["relay_ziele"] + hc.get("relay_ziele", [])
            usd_rein = 0.0
            if basis != NULL:  # erst etwas HYPE fuers Gas, dann der Rest als USDC
                if we.eth() * hc.get("hype_usd_schaetzung", 40) / 1e18 < hc["gas_reserve_usd"]:
                    r = relay(wh, we, NULL, NULL, gas_eth, erlaubt, hc["max_bruecke_prozent"], "Brücke Gas nach Elysium")
                    usd_rein += r[0]
                    frei -= gas_eth
            r = relay(wh, we, NULL, basis, frei, erlaubt, hc["max_bruecke_prozent"], f"Brücke {name} → Elysium")
            usd_rein += r[0]
            h.update({"phase": "rein", "heim": name, "usd_rein": round(usd_rein, 2), "rein_ab": int(time.time()),
                      "hype_usd": (r[1] / (r[2] / 1e18)) if basis == NULL and r[2] else None})
            m.append(f"🌉 Brücke {name} → Elysium: {r[0]:.2f} $ rein, {r[1]:.2f} $ angekommen")

        if h["phase"] == "rein":
            we = w_ely()
            s0 = v4.slot0(we.chain, a, h["pool_id"])
            unten, oben = v4.bereich(s0["tick"], key[3], hc["bereich_prozent"])
            anteil1 = v4.anteil_eins(s0["sqrtp"], unten, oben)
            reserve_nativ = int(hc["gas_reserve_usd"] / (h.get("hype_usd") or hc.get("hype_usd_schaetzung", 40)) * 1e18)
            b = v4.bestand(we, basis) - (reserve_nativ if basis == NULL else 0)
            if b <= 0:
                raise RuntimeError("kein Guthaben auf Elysium")
            basis_ist_0 = key[0] == basis
            if not h.get("getauscht"):  # bei einem Neuversuch (z. B. Anlegen fehlgeschlagen) nicht noch einmal tauschen
                anteil_x = anteil1 if basis_ist_0 else 1 - anteil1
                menge = int(b * anteil_x)
                erwartet = v4.quote(we.chain, a, key, basis_ist_0, menge)
                bekommen = v4.tauschen(we, a, key, basis_ist_0, menge, erwartet * (100 - hc["toleranz_prozent"]) // 100,
                                       f"Hype: Tausch für {h['paar']}")
                h["getauscht"] = True
                if bekommen < erwartet * 0.95:
                    h["phase"] = "raus_ohne_position"
                    raise RuntimeError(f"Token kommt mit Abzug an ({bekommen} statt {erwartet}), Steuer-Token? Breche ab")
            m0 = v4.bestand(we, key[0]) - (reserve_nativ if key[0] == NULL else 0)
            m1 = v4.bestand(we, key[1])
            tid, liq = v4.praegen(we, a, key, unten, oben, m0, m1, s0["sqrtp"])
            dez = [18 if k == NULL else v4.call(we.chain, k, "decimals()", [], [], ["uint8"])[0] for k in key[:2]]
            h.update({"phase": "drin", "token_id": tid, "unten": unten, "oben": oben, "start": int(time.time()),
                      "kurs_ein": _preis_x(key, basis, s0["sqrtp"], dez[0], dez[1]), "dez": dez})
            if h["test"]:
                wz.setdefault("getestet", []).append("Elysium-V4")
            m.append(f"💰 Hype rein: {h['paar']} auf Elysium, ±{hc['bereich_prozent']} %, Einsatz ca. "
                     f"{h['usd_rein']:.2f} $" + (" (Testrunde)" if h["test"] else ""))
            return m

        if h["phase"] == "drin":
            we = w_ely()
            s0 = v4.slot0(we.chain, a, h["pool_id"])
            kurs = _preis_x(key, basis, s0["sqrtp"], *h["dez"])
            veraenderung = 100 * (kurs / h["kurs_ein"] - 1)
            dauer_h = (time.time() - h["start"]) / 3600
            grund = None
            if not (h["unten"] <= s0["tick"] < h["oben"]):
                grund = "Kurs aus dem Bereich"
            elif veraenderung <= -hc["max_fall_prozent"]:
                grund = f"Token {veraenderung:.0f} % seit Einstieg"
            elif dauer_h >= (e.get("test_dauer_h", 1) if h["test"] else hc["max_stunden"]):
                grund = f"nach {dauer_h:.0f} h" + (" (Testrunde)" if h["test"] else "")
            else:
                apr = _vfat_apr(h["id"])
                h["apr_jetzt"] = apr
                if apr is not None and apr < hc["min_apr_bleiben"]:
                    grund = f"APR nur noch {round(apr):,} %".replace(",", ".")
            h["kurs_aenderung"] = round(veraenderung, 1)
            if not grund:
                return m
            h["grund"] = grund
            v4.verbrennen(we, a, key, h["token_id"])
            h["phase"] = "raus_ohne_position"

        if h["phase"] == "raus_ohne_position":
            we = w_ely()
            x = key[1] if key[0] == basis else key[0]
            menge = v4.bestand(we, x)
            if menge > 0:
                x_ist_0 = key[0] == x
                erwartet = v4.quote(we.chain, a, key, x_ist_0, menge)
                v4.tauschen(we, a, key, x_ist_0, menge, erwartet * (100 - hc["toleranz_prozent"]) // 100,
                            f"Hype: {h['paar']} zurück tauschen")
            h["phase"] = "bruecke_zurueck"

        if h["phase"] == "bruecke_zurueck":
            we = w_ely()
            heim = h.get("heim") or "Base"
            wh = w_heim(heim)
            if basis == NULL:
                reserve_nativ = int(hc["gas_reserve_usd"] / (h.get("hype_usd") or hc.get("hype_usd_schaetzung", 40)) * 1e18)
                menge = we.eth() - reserve_nativ
            else:
                menge = v4.bestand(we, basis)
            erlaubt = e["relay_ziele"] + hc.get("relay_ziele", [])
            r = relay(we, wh, basis, NULL, menge, erlaubt, hc["max_bruecke_prozent"], f"Brücke Elysium → {heim}")
            ergebnis = round(r[1] - h.get("usd_rein", 0), 2)
            wz.setdefault("hype_geschlossen", []).append({**{k: h.get(k) for k in (
                "paar", "id", "start", "grund", "usd_rein", "test", "kurs_aenderung")}, "usd_raus": round(r[1], 2),
                "ende": int(time.time()), "ergebnis_usd": ergebnis})
            wz["hype"] = None
            m.append(f"🔄 Hype raus: {h['paar']} ({h.get('grund', '')}). Zurück auf {heim}: {r[1]:.2f} $, "
                     f"Ergebnis gemessen {ergebnis:+.2f} $ (inkl. Brücken und Gas). Der Bot handelt wieder normal.")
    except Exception as ex:
        h["fehler"] = str(ex)[:300]
        schl = f"hype:{h.get('phase')}"
        gem = wz.setdefault("warnung_gemeldet", {})
        if jetzt - gem.get(schl, 0) > 3 * 3600:
            gem[schl] = int(jetzt)
            m.append(f"⚠️ Hype ({h.get('paar')}, Schritt {h.get('phase')}): {str(ex)[:250]}")
        print("Hype-Handel:", ex)
    return m


def probe(konfig, bot, cache):
    """Nur lesen (alle 6 h): Relay-Angebote in beide Richtungen, um die Ziele auf Elysium zu sehen."""
    hc = konfig.get("hype_handel") or {}
    st = cache.setdefault("hype_probe2", {})
    if time.time() - st.get("zeit", 0) < 6 * 3600:
        return st
    ely = hc["chain_id"]
    erg = {"zeit": int(time.time())}
    for name, (von, nach, vc, nc, menge) in {
        "base_eth_zu_ely_usdc": (8453, ely, NULL, hc["usdc"], 10 ** 15),
        "base_eth_zu_ely_hype": (8453, ely, NULL, NULL, 10 ** 15),
        "ely_usdc_zu_base_eth": (ely, 8453, hc["usdc"], NULL, 2 * 10 ** 6),
        "ely_hype_zu_base_eth": (ely, 8453, NULL, NULL, 3 * 10 ** 16),
    }.items():
        try:
            q = _relay_quote(von, nach, vc, nc, menge, bot)
            erg[name] = {"rein_usd": _usd(q, "currencyIn"), "raus_usd": _usd(q, "currencyOut"), "ziele": _ziele(q)}
        except Exception as ex:
            erg[name] = {"fehler": str(ex)[:200]}
    cache["hype_probe2"] = erg
    return erg
