"""Hype-Farmen auf jeder guenstigen Chain per Ja-Knopf, ueber vfat (Stefan 08.12.2026).

Stefan: "Wenn es eine Hype-Farm ist, ist mir wurscht auf welcher Chain. Wenn eine Chain guenstig ist, soll er
einsteigen. Wir nehmen die Rewards mit und dann steigen wir wieder aus." Auch seine eigene vfat-Farm darf
der Bot dafuer schliessen.

Warum vfat: Hype-Farmen sind auf vielen Chains und DEXen; eigener Vertragscode je Chain waere zu viel.
vfat liefert fertige Transaktionen (Ein- und Ausstieg ueber den Sickle der Bot-Wallet), der Bot prueft und
signiert sie selbst. Unterstuetzt: Uniswap-V4-Farmen auf den Chains in hype_handel.chains (PositionManager je
Chain dort eingetragen).

Ablauf (Zustand wz["hype"], phase):
  ausstieg_hand    Stefans vfat-Farm schliessen, alles in die native Waehrung ihrer Chain
  ausstieg_normal  warten, bis die normale Bot-Farm geschlossen ist (Geld als ETH auf Base/Robinhood)
  bruecke_hin      native Waehrung per Relay zur Ziel-Chain (entfaellt auf derselben Chain)
  rein             vfat-Einstieg mit der nativen Waehrung, Bereich +-bereich_prozent
  suchen           neue Position in den vfat-Daten finden (NFT-Nummer, Wert, Kurs)
  drin             raus ohne Rueckfrage: aus dem Bereich, Token -max_fall_prozent seit Einstieg,
                   APR unter min_apr_bleiben, nach max_stunden
  raus             vfat-Ausstieg in die native Waehrung (Belohnungen/Gebuehren inklusive)
  bruecke_zurueck  per Relay als ETH nach Base; danach handelt der Bot wieder normal
Jede Transaktion: Angebots-Pruefungen hier, dann estimateGas an der Chain (Wallet.senden).
"""
import json
import time
import urllib.parse
import urllib.request

import ausfuehrung
import handposition
from rpc import Chain

NATIV = "0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
NULL = "0x" + "0" * 40
QUOTE = "https://quote.vfat.io/v4/"


# ---------------- vfat-Angebote ----------------

def _get(pfad, params):
    req = urllib.request.Request(QUOTE + pfad + "?" + urllib.parse.urlencode(params),
                                 headers={"user-agent": "farmbot/1.0", "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def _post(pfad, body):
    req = urllib.request.Request(QUOTE + pfad, data=json.dumps(body).encode(),
                                 headers={"user-agent": "farmbot/1.0", "accept": "application/json",
                                          "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


class Abbruch(RuntimeError):
    """Umstieg geht nicht (z. B. zu wenig Guthaben): nicht bei jedem Lauf neu versuchen, sondern beenden."""


def _ohne_automatik(pool, pool_id):
    rc = {"rewardBehavior": 0, "harvestTokenOut": NULL}
    return {"pool": pool, "poolId": pool_id, "autoRebalance": False,
            "rebalanceConfig": {"tickSpacesBelow": 0, "tickSpacesAbove": 0, "bufferTicksBelow": 0, "bufferTicksAbove": 0,
                                "dustBP": "0", "priceImpactBP": "0", "slippageBP": "0", "cutoffTickLow": -887272,
                                "cutoffTickHigh": 887272, "delayMin": 0, "rewardConfig": rc},
            "automateRewards": False, "rewardConfig": rc, "autoExit": False,
            "exitConfig": {"triggerTickHigh": 0, "triggerTickLow": 0, "exitTokenOutLow": NULL, "exitTokenOutHigh": NULL,
                           "priceImpactBP": "0", "slippageBP": "0"}}


def _preiseinfluss(steps):
    """Groesster Preiseinfluss (in %) aller Tausche eines Angebots."""
    werte = []

    def sammeln(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "swaps" and isinstance(v, list):
                    werte.extend(abs(float(s.get("priceImpact") or 0)) for s in v if isinstance(s, dict))
                else:
                    sammeln(v)
        elif isinstance(x, list):
            for v in x:
                sammeln(v)
    sammeln(steps)
    return max(werte or [0.0])


def _kodieren(d):
    import notausstieg
    return notausstieg.kodieren(d)


def _pruefen(q, bot, chain_id, funktion, wert, hc):
    if "data" not in q:
        raise RuntimeError(f"vfat-Angebot ohne Transaktion ({q.get('gasEstimateStatus')}, "
                           f"{json.dumps(q.get('failureDetails'))[:200]})")
    d = q["data"]
    if int(d["chainId"]) != chain_id or (q.get("from") or "").lower() != bot:
        raise RuntimeError("vfat-Angebot für falsche Chain oder Wallet")
    if d.get("functionName") != funktion:
        raise RuntimeError(f"vfat-Angebot ruft {d.get('functionName')} statt {funktion}")
    if int(d.get("value") or 0) != wert:
        raise RuntimeError("vfat-Angebot will einen anderen Betrag mitschicken")
    if d.get("expiresAt") and int(d["expiresAt"]) < time.time():
        raise RuntimeError("vfat-Angebot schon abgelaufen")
    pi = _preiseinfluss(q.get("steps"))
    if pi > hc["vfat_max_preiseinfluss_prozent"]:
        raise RuntimeError(f"Preiseinfluss {pi:.1f} % zu hoch (Pool zu dünn)")
    return d


def tausch_in_nativ(w, token, menge, hc, was):
    """Token -> native Waehrung ueber das vfat-Tauschangebot (Kyber/0x/...), wie hand-raus (13.12.2026).
    Noetig fuer Token, die vfat im Ausstieg nicht selbst tauschen kann (z. B. HERMES: "Invalid token")."""
    import urllib.error
    max_pi = hc.get("tausch_max_preiseinfluss_prozent", 10)
    try:
        q = _get("swap", {"chainId": w.chain.chain_id, "walletAddress": w.adr, "fromTokenAddress": token,
                          "toTokenAddress": NATIV, "amount": str(menge), "slippage": hc["vfat_slippage_prozent"],
                          "priceImpact": max_pi})
    except urllib.error.HTTPError as ex:
        raise RuntimeError(f"vfat-Tausch {ex.code}")
    routen = [x for x in q.get("routes", []) if x["route"].get("verified") is not False]
    if not routen:
        raise RuntimeError(f"kein Tauschweg für {token[:10]}…")
    rt, d = routen[0]["route"], routen[0]["data"]
    if d["from"].lower() != w.adr or int(d.get("value") or 0) != 0 or d["to"].lower() != rt["targetAddress"].lower():
        raise RuntimeError("vfat-Tauschangebot passt nicht")
    if rt["out"]["token"]["address"].lower() != NATIV:
        raise RuntimeError("vfat-Tausch nicht in die native Währung")
    pi = abs(float(rt.get("priceImpact") or 0))
    if pi > max_pi:
        raise RuntimeError(f"Preiseinfluss {pi:.1f} % zu hoch")
    spender = rt["approvalAddress"].lower()
    w.senden(token, "0x095ea7b3" + spender[2:].rjust(64, "0") + hex(menge)[2:].rjust(64, "0"), 0,
             f"Freigabe {rt['in']['token']['symbol']} für Tausch")
    w.senden(d["to"], d["data"], 0, was + f": {rt['in']['token']['symbol']} tauschen")


def ausstieg(w, pos, hc, was, notfall=False):
    """vfat-Position komplett schliessen, alles in die native Waehrung. pos: chain_id, farm, nft, nft_manager,
    pool_id, wert_usd. Gibt den erhaltenen Betrag (wei) zurueck.
    notfall: kann vfat nicht direkt in die native Waehrung aussteigen (Pool zu duenn, Token nicht gelistet),
    trotzdem raus in die beiden Pool-Token und diese danach einzeln per vfat-Tausch in die native Waehrung."""
    p = {"chainId": pos["chain_id"], "walletAddress": w.adr, "farmAddress": pos["farm"], "tokenAddress": NATIV,
         "nftId": pos["nft"], "nftManagerAddress": pos["nft_manager"], "poolId": pos.get("pool_id") or "",
         "slippage": hc["vfat_slippage_prozent"], "priceImpact": hc["vfat_max_preiseinfluss_prozent"],
         "runValidation": "true"}
    try:
        d = _pruefen(_get("exit-nft-to-token", p), w.adr, pos["chain_id"], "exit", 0, hc)
    except RuntimeError as ex:
        if not notfall:
            raise
        print("Hype: Ausstieg in nativ geht nicht, nehme die Pool-Token:", ex)
        p.pop("tokenAddress")
        q = _get("exit-nft-to-underlying", p)
        if "data" not in q:
            raise RuntimeError(f"vfat bietet keinen Ausstieg an ({q.get('gasEstimateStatus')})")
        d = q["data"]
        if int(d["chainId"]) != pos["chain_id"] or (q.get("from") or "").lower() != w.adr or int(d.get("value") or 0):
            raise RuntimeError("vfat-Ausstiegsangebot passt nicht")
        pos["nur_token"] = True
        pos["token_raus"] = sorted({x["token"]["address"].lower() for teil in ("withdraw", "harvest")
                                    for x in ((q.get("steps") or {}).get(teil) or {}).get("out", [])
                                    if x["token"]["address"].lower() != NATIV})
    p = d["args"][0] if d.get("args") else {}
    if isinstance(p, dict) and str(p.get("tokenId", pos["nft"])) != str(pos["nft"]):
        raise RuntimeError("vfat-Ausstieg für eine andere Position")
    vorher = w.eth()
    w.senden(d["address"], _kodieren(d), 0, was)
    time.sleep(3)
    rest = []
    for t in pos.get("token_raus") or []:
        menge = w.bestand(t)
        if menge <= 0:
            continue
        try:
            tausch_in_nativ(w, t, menge, hc, was)
            time.sleep(2)
        except Exception as ex:
            print("Hype: Tausch", t, ex)
            rest.append(t)
    pos["rest_token"] = rest
    return w.eth() - vorher


def einstieg(w, ziel, menge, hc, was):
    """vfat-Einstieg mit nativer Waehrung in eine Uniswap-V4-Farm, Bereich +-bereich_prozent."""
    body = {"chainId": ziel["chain_id"], "walletAddress": w.adr, "farmAddress": ziel["farm"],
            "nftManagerAddress": ziel["nft_manager"], "poolId": ziel["pool_id"], "tokenAddress": NATIV,
            "amount": str(menge), "minPricePercentage": hc["bereich_prozent"],
            "maxPricePercentage": hc["bereich_prozent"], "slippage": hc["vfat_slippage_prozent"],
            "priceImpact": hc["vfat_max_preiseinfluss_prozent"], "runValidation": True,
            "nftSettings": _ohne_automatik(ziel["farm"], ziel["pool_id"])}
    q = _post("deposit-token-to-nft", body)
    d = _pruefen(q, w.adr, ziel["chain_id"], "deposit", menge, hc)
    w.senden(d["address"], _kodieren(d), menge, was)


# ---------------- Ziel-Farm pruefen (fuer den Knopf) ----------------

def ziel_aus_treffer(t, hc):
    """Kann der Bot in diese Hype-Farm per vfat? Gibt (ziel, None) oder (None, grund)."""
    ch = (hc.get("chains") or {}).get(t["chain"])
    if not ch:
        return None, f"Chain {t['chain']} nicht freigegeben"
    if (t.get("protokoll") or "") != "Uniswap V4":
        return None, f"nur Uniswap V4 ({t.get('protokoll')})"
    teile = t["id"].split(":")
    pid = t["id"].split("poolId=")[1].split(":")[0] if "poolId=" in t["id"] else ""
    if not pid or len(teile) < 2:
        return None, "Pool-Kennung fehlt"
    mgr = (ch.get("nft_manager") or {}).get("uniswap_v4")
    if not mgr:
        return None, f"PositionManager für {t['chain']} nicht eingetragen"
    return {"chain": t["chain"], "chain_id": ch["id"], "farm": teile[1].lower(), "pool_id": pid.lower(),
            "nft_manager": mgr, "id": t["id"], "paar": t["paar"]}, None


# ---------------- Ablauf ----------------

def _wallet(hc, name, schluessel, log):
    ch = hc["chains"][name]
    w = ausfuehrung.Wallet(Chain(name, ch["rpc"], ch["id"]), schluessel, log, ch.get("wnativ") or ch["usd"], ch["usd"])
    w.prio_rpc = True
    return w


def _relay_nativ(w_von, w_nach, menge, erlaubt, hc, was):
    import hype_handel
    return hype_handel.relay(w_von, w_nach, hype_handel.NULL, hype_handel.NULL, menge, erlaubt,
                             hc["max_bruecke_prozent"], was)


def _nativ_usd(chain_id, bot):
    """Kurs der nativen Waehrung in Dollar ueber ein kleines Relay-Angebot nach Base (nur lesen)."""
    import hype_handel
    ziel = 8453 if chain_id != 8453 else 42161
    for menge in (10 ** 16, 10 ** 15):
        try:
            q = hype_handel._relay_quote(chain_id, ziel, hype_handel.NULL, hype_handel.NULL, menge, bot)
            usd = hype_handel._usd(q, "currencyIn")
            if usd > 0:
                return usd / (menge / 1e18)
        except Exception as ex:
            print("Hype: Kurs", chain_id, ex)
    return None


def _reserve(w, hc):
    kurs = _nativ_usd(w.chain.chain_id, w.adr)
    if not kurs:
        raise RuntimeError(f"kein Kurs für die native Währung auf {w.chain.name}")
    return int(hc["gas_reserve_usd"] / kurs * 1e18), kurs


def eigene_position(pos_liste, h):
    for p in pos_liste:
        if p["chain_id"] == h["chain_id"] and p.get("pool_id") == h["pool_id"] and (not h.get("nft") or str(p.get("nft")) == str(h["nft"])):
            return p
    return None


def starten(fg, wz, hand, hc_chains=None):
    """Nach "Ja": Zustand anlegen. Mit Stefans Farm zuerst deren Ausstieg, sonst die normale Bot-Farm."""
    hc_chains = hc_chains or {}
    h = {**fg, "seit": int(time.time()), "phase": "ausstieg_normal", "quelle": None}
    if hand:
        p = hand[0]
        h["hand"] = {k: p.get(k) for k in ("id", "paar", "chain", "chain_id", "farm", "nft", "nft_manager", "pool_id", "wert_usd")}
        if not h["hand"]["nft_manager"] and p.get("protokoll") == "Uniswap V4":
            h["hand"]["nft_manager"] = ((hc_chains.get(p["chain"]) or {}).get("nft_manager") or {}).get("uniswap_v4")
        h["phase"] = "ausstieg_hand"
    wz["hype"] = h
    return (f"🔥 Umstieg in {fg['paar']} ({fg['chain']}) gestartet."
            + (f" Zuerst schließe ich deine Farm {h['hand']['paar']}." if hand else " Zuerst raus aus der normalen Farm."))


def schritt(konfig, wz, schluessel, cache, alle_positionen):
    """Bringt den Hype-Umstieg einen Schritt weiter. Gibt Telegram-Meldungen zurueck."""
    hc = konfig["hype_handel"]
    e = konfig["echt"]
    h = wz.get("hype")
    if not h or h.get("art") != "vfat":
        return []
    m = []
    log = wz.setdefault("protokoll", [])
    erlaubt = e["relay_ziele"] + hc.get("relay_ziele", [])
    # 16.12.2026: Ein Umstieg (ALM/USDT, Ja vom 10.12.) hing 6 Tage vor dem Einstieg fest ("zu wenig Guthaben"),
    # hielt die ganze Zeit den Bot an und schickte am 15.12. Geld, das Stefan gerade auf Base gelegt hatte,
    # ungefragt nach BNB. Darum: wer nach max_vorlauf_stunden noch nicht drin ist, wird beendet.
    vorlauf_h = (time.time() - h.get("seit", time.time())) / 3600
    if h["phase"] in VOR_EINSTIEG and vorlauf_h > hc.get("max_vorlauf_stunden", 2):
        return m + _abbrechen(wz, h, hc, schluessel, log, erlaubt,
                              f"seit {vorlauf_h:.0f} h nicht eingestiegen ({h.get('fehler') or 'kein Grund bekannt'})")
    try:
        if h["phase"] == "ausstieg_hand":
            hp = h["hand"]
            if hp["chain"] not in hc["chains"]:
                raise RuntimeError(f"deine Farm liegt auf {hp['chain']}, dort kann der Bot nicht aussteigen")
            w = _wallet(hc, hp["chain"], schluessel, log)
            if not h.get("hand_tx"):
                if not eigene_position(alle_positionen, {"chain_id": hp["chain_id"], "pool_id": hp["pool_id"], "nft": hp["nft"]}):
                    raise RuntimeError("deine Farm ist in den vfat-Daten nicht mehr zu sehen, nichts geschlossen")
                grund = vorpruefung(h, [hp], hc, w.adr, erlaubt)
                if grund:
                    raise RuntimeError(grund)
                kurs = _nativ_usd(w.chain.chain_id, w.adr)
                bekommen = ausstieg(w, hp, hc, f"Deine Farm {hp['paar']} schließen (Umstieg)", notfall=True)
                h["hand_tx"] = True
                usd = bekommen / 1e18 * (kurs or 0)
                h["usd_aus_hand"] = round(usd, 2)
                m.append(f"💰 Deine Farm {hp['paar']} geschlossen: ca. {handposition._geld(usd)} $ (vorher ca. {handposition._geld(hp['wert_usd'])} $).")
                if hp.get("rest_token"):
                    m.append(f"⚠️ Nicht tauschbar, liegt in der Bot-Wallet auf {hp['chain']}: "
                             + ", ".join(t[:10] + "…" for t in hp["rest_token"]))
            h.update({"quelle": hp["chain"], "phase": "bruecke_hin"})

        if h["phase"] == "ausstieg_normal":
            if wz.get("position"):
                return m  # die normale Ausfuehrung steigt in diesem Lauf aus
            heime = [(n, _wallet(hc, n, schluessel, log)) for n in ("Base", "Robinhood") if n in hc["chains"]]
            h.update({"quelle": max(heime, key=lambda x: x[1].eth())[0], "phase": "bruecke_hin"})

        if h["phase"] == "bruecke_hin":
            if h["quelle"] != h["chain"]:
                wv, wz_ = _wallet(hc, h["quelle"], schluessel, log), _wallet(hc, h["chain"], schluessel, log)
                res, kurs_q = _reserve(wv, hc)
                menge = wv.eth() - res
                if menge * kurs_q / 1e18 < hc.get("min_einsatz_usd", 10):
                    raise Abbruch(f"zu wenig Guthaben auf {h['quelle']} ({menge / 1e18 * kurs_q:.2f} $)")
                h["bruecke_zeit"] = int(time.time())  # ab hier ist Geld unterwegs: nie ein zweites Mal schicken
                h["phase"] = "rein"
                try:
                    r = _relay_nativ(wv, wz_, menge, erlaubt, hc, f"Brücke {h['quelle']} → {h['chain']}")
                    m.append(f"🌉 Brücke {h['quelle']} → {h['chain']}: {handposition._geld(r[0])} $ rein, {handposition._geld(r[1])} $ angekommen")
                except RuntimeError as ex:
                    if "noch nicht angekommen" not in str(ex):
                        h["phase"] = "bruecke_hin"
                        h.pop("bruecke_zeit", None)
                        raise
                    m.append(f"🌉 Brücke {h['quelle']} → {h['chain']} gesendet, Geld noch unterwegs.")
                    return m
            h["phase"] = "rein"

        if h["phase"] == "rein":
            w = _wallet(hc, h["chain"], schluessel, log)
            res, kurs = _reserve(w, hc)
            menge = w.eth() - res
            if menge * kurs / 1e18 < hc.get("min_einsatz_usd", 10):
                if time.time() - h.get("bruecke_zeit", 0) < 1800:
                    return m  # Brücke noch unterwegs
                raise Abbruch(f"zu wenig Guthaben auf {h['chain']} ({menge / 1e18 * kurs:.2f} $)")
            einstieg(w, h, menge, hc, f"Hype rein: {h['paar']}")
            h.update({"phase": "suchen", "usd_rein": round(menge / 1e18 * kurs, 2), "rein_zeit": int(time.time())})
            m.append(f"💰 Hype rein: {h['paar']} auf {h['chain']}, ±{hc['bereich_prozent']} %, ca. {handposition._geld(h['usd_rein'])} $")
            return m  # vfat braucht etwas, bis die Position in den Daten steht

        if h["phase"] == "suchen":
            p = eigene_position(alle_positionen, h)
            if not p:
                if time.time() - h["rein_zeit"] > 3 * 3600:
                    raise RuntimeError("neue Position nach 3 h noch nicht in den vfat-Daten")
                return m
            h.update({"phase": "drin", "nft": p["nft"], "start": int(time.time()), "kurs_ein": p.get("token_kurs"),
                      "wert_ein": p["wert_usd"]})

        if h["phase"] == "drin":
            p = eigene_position(alle_positionen, h)
            if not p:
                return m  # vfat-Daten gerade nicht da: naechster Lauf
            h["wert_jetzt"], h["apr_jetzt"] = p["wert_usd"], p.get("apr")
            dauer_h = (time.time() - h["start"]) / 3600
            veraenderung = None
            if h.get("kurs_ein") and p.get("token_kurs"):
                veraenderung = 100 * (p["token_kurs"] / h["kurs_ein"] - 1)
                h["kurs_aenderung"] = round(veraenderung, 1)
            grund = None
            if p.get("im_bereich") is False:
                grund = "Kurs aus dem Bereich"
            elif veraenderung is not None and veraenderung <= -hc["max_fall_prozent"]:
                grund = f"Token {veraenderung:.0f} % seit Einstieg"
            elif p.get("apr") is not None and p["apr"] < hc["min_apr_bleiben"]:
                grund = f"APR nur noch {round(p['apr']):,} %".replace(",", ".")
            elif dauer_h >= hc["max_stunden"]:
                grund = f"nach {dauer_h:.0f} h"
            if not grund:
                return m
            h.update({"grund": grund, "phase": "raus", "farm_pos": {**{k: p.get(k) for k in (
                "chain_id", "farm", "nft", "pool_id", "wert_usd")}, "nft_manager": h["nft_manager"]}})

        if h["phase"] == "raus":
            w = _wallet(hc, h["chain"], schluessel, log)
            if eigene_position(alle_positionen, h):
                ausstieg(w, h["farm_pos"], hc, f"Hype raus: {h['paar']} ({h['grund']})", notfall=True)
                if h["farm_pos"].get("rest_token"):
                    m.append(f"⚠️ {h['paar']}: ausgestiegen, aber nicht alles tauschbar. Liegt in der Bot-Wallet auf "
                             f"{h['chain']}: " + ", ".join(t[:10] + "…" for t in h["farm_pos"]["rest_token"]))
            h["phase"] = "bruecke_zurueck"

        if h["phase"] == "bruecke_zurueck":
            heim = hc.get("heim", "Base")
            w = _wallet(hc, h["chain"], schluessel, log)
            res, kurs = _reserve(w, hc)
            menge = w.eth() - res
            raus_usd = max(0, menge) / 1e18 * kurs
            if h["chain"] != heim and menge * kurs / 1e18 > 1:
                r = _relay_nativ(w, _wallet(hc, heim, schluessel, log), menge, erlaubt, hc, f"Brücke {h['chain']} → {heim}")
                raus_usd = r[1]
            ergebnis = round(raus_usd - h.get("usd_rein", 0), 2)
            wz.setdefault("hype_geschlossen", []).append({**{k: h.get(k) for k in (
                "paar", "chain", "id", "start", "grund", "usd_rein", "kurs_aenderung", "hand")},
                "usd_raus": round(raus_usd, 2), "ende": int(time.time()), "ergebnis_usd": ergebnis})
            wz["hype"] = None
            if not h.get("usd_rein"):
                m.append(f"↩️ {h['paar']}: nicht eingestiegen. {handposition._geld(raus_usd)} $ zurück auf {heim}.")
            else:
                m.append(f"🔄 Hype raus: {h['paar']} ({h.get('grund', '')}). Zurück auf {heim}: {handposition._geld(raus_usd)} $, "
                         f"Ergebnis gemessen {'+' if ergebnis >= 0 else '−'}{handposition._geld(abs(ergebnis))} $ (inkl. Brücken und Gas). Der Bot handelt wieder normal.")
    except Abbruch as ex:
        print("Hype-vfat Abbruch:", ex)
        h["fehler"] = str(ex)[:300]
        m += _abbrechen(wz, h, hc, schluessel, log, erlaubt, str(ex))
    except Exception as ex:
        h["fehler"] = str(ex)[:300]
        gem = wz.setdefault("warnung_gemeldet", {})
        schl = f"hype:{h.get('seit')}:{h.get('phase')}"  # erster Fehler nach jedem Ja wird immer gemeldet
        if time.time() - gem.get(schl, 0) > 3 * 3600:
            gem[schl] = int(time.time())
            m.append(f"⚠️ Hype ({h.get('paar')}, Schritt {h.get('phase')}): {str(ex)[:250]}")
        # bevor irgendetwas bewegt wurde, nicht ewig festhaengen: Umstieg abbrechen
        if h.get("phase") in ("ausstieg_hand", "ausstieg_normal") and not h.get("hand_tx"):
            wz["hype"] = None
            m.append("Umstieg abgebrochen, es wurde nichts bewegt.")
        print("Hype-vfat:", ex)
    return m


VOR_EINSTIEG = ("ausstieg_hand", "ausstieg_normal", "bruecke_hin", "rein")


def _abbrechen(wz, h, hc, schluessel, log, erlaubt, grund):
    """Umstieg vor dem Einstieg beenden. Liegt schon Geld auf der Ziel-Chain (Brücke war durch), geht es per
    Relay zurück nach heim. Danach handelt der Bot wieder normal bzw. ruht wegen Stefans Farm."""
    paar = h.get("paar")
    text = f"⏹️ Umstieg in {paar} beendet: {grund}."
    heim = hc.get("heim", "Base")
    if h.get("phase") == "rein" and h.get("bruecke_zeit") and h.get("chain") != heim:
        try:
            w = _wallet(hc, h["chain"], schluessel, log)
            res, kurs = _reserve(w, hc)
            menge = w.eth() - res
            if menge * kurs / 1e18 > 1:
                r = _relay_nativ(w, _wallet(hc, heim, schluessel, log), menge, erlaubt, hc, f"Brücke {h['chain']} → {heim}")
                text += f" {handposition._geld(r[1])} $ zurück auf {heim}."
        except Exception as ex:
            text += f" Rückweg nach {heim} ging nicht ({str(ex)[:120]}), das Geld liegt auf {h['chain']}."
    elif h.get("hand_tx"):
        text += f" Das Geld aus deiner Farm liegt als native Währung auf {h.get('quelle')}."
    else:
        text += " Es wurde nichts eingesetzt."
    wz.setdefault("hype_geschlossen", []).append({"paar": paar, "chain": h.get("chain"), "id": h.get("id"),
                                                  "grund": "abgebrochen: " + grund[:150], "ende": int(time.time())})
    wz["hype"] = None
    return [text]


def vorpruefung(ziel, hand, hc, bot, erlaubt):
    """Vor dem Knopf und vor dem Schliessen von Stefans Farm: geht die Brücke, und ist der Ziel-Pool dick genug?
    Gibt None (ok) oder den Grund zurueck. Bewegt nichts."""
    import hype_handel
    quelle = hand[0]["chain"] if hand else "Base"
    wert = hand[0]["wert_usd"] if hand else 100
    try:
        if quelle != ziel["chain"]:
            q = hype_handel._relay_quote(hc["chains"][quelle]["id"], ziel["chain_id"], hype_handel.NULL,
                                         hype_handel.NULL, 10 ** 16, bot)
            fremd = [z["to"] for z in hype_handel._ziele(q) if z["to"] not in {a.lower() for a in erlaubt}]
            if fremd:
                return f"Brücke {quelle} → {ziel['chain']} geht an unbekannte Adresse {fremd[0][:10]}…"
        kurs = _nativ_usd(ziel["chain_id"], bot)
        if not kurs:
            return "kein Kurs für die Ziel-Chain"
        body = {"chainId": ziel["chain_id"], "walletAddress": bot, "farmAddress": ziel["farm"],
                "nftManagerAddress": ziel["nft_manager"], "poolId": ziel["pool_id"], "tokenAddress": NATIV,
                "amount": str(int(wert / kurs * 1e18)), "minPricePercentage": hc["bereich_prozent"],
                "maxPricePercentage": hc["bereich_prozent"], "slippage": hc["vfat_slippage_prozent"],
                "priceImpact": hc["vfat_max_preiseinfluss_prozent"], "runValidation": False,
                "nftSettings": _ohne_automatik(ziel["farm"], ziel["pool_id"])}
        q = _post("deposit-token-to-nft", body)
        if "data" not in q:
            return "vfat bietet keinen Einstieg an"
        pi = _preiseinfluss(q.get("steps"))
        if pi > hc["vfat_max_preiseinfluss_prozent"]:
            return f"Pool zu dünn: Preiseinfluss {pi:.0f} % bei {wert:.0f} $"
    except Exception as ex:
        return f"Vorprüfung fehlgeschlagen ({str(ex)[:80]})"
    return None


def fragen_senden(treffer, cache, api, chat, hand, hc, bot, erlaubt):
    """Eine klare Ja/Nein-Frage fuer die beste ausfuehrbare Hype-Farm (Stefan 08.12.2026: "Warum ist das so
    kompliziert?"). Gibt True zurueck, wenn die Treffer erledigt sind (gefragt oder keiner ausfuehrbar)."""
    import html
    from v4 import keccak
    rf = cache.setdefault("rueckfrage", {})
    offen = rf.setdefault("offen", {})
    jetzt = time.time()
    beste = None
    for t in sorted(treffer, key=lambda x: -x["apr"]):
        ziel, grund = ziel_aus_treffer(t, hc)
        if ziel:
            grund = vorpruefung(ziel, hand, hc, bot, erlaubt)
        if grund:
            print("Hype: kein Knopf für", t["paar"], "-", grund)
            continue
        beste = (t, ziel)
        break
    if not beste:
        return True
    t, ziel = beste
    k = "h" + keccak(text=t["id"]).hex()[:10]
    offen[k] = {"paar": t["paar"], "apr": round(t["apr"]), "stunden": 1, "bis": jetzt + 3600,
                "hype": {**ziel, "art": "vfat", "apr": round(t["apr"])}}
    paar = html.escape(t["paar"])
    gebuehr = f" · {t['gebuehr'] / 10000:g} % Gebühr" if isinstance(t.get("gebuehr"), (int, float)) else ""
    link = "https://vfat.io/farm?farmId=" + urllib.parse.quote(t["id"], safe="")
    z = [f"🔥 <b>Umsteigen in {paar}?</b>",
         f"{html.escape(t['chain'])} · ca. {handposition._zahl(t['apr'])} % APR{gebuehr}"]
    if t.get("umstieg"):
        z.append(f"Warum: {t['umstieg']}.")
    if hand:
        z.append(f"Bei Ja schließe ich deine Farm {html.escape(hand[0]['paar'])} und steige in {paar} ein.")
    else:
        z.append(f"Bei Ja steige ich mit dem Bot-Topf in {paar} ein.")
    z.append("Raus gehe ich von selbst, sobald es sich nicht mehr lohnt, und melde jeden Schritt.")
    z.append(f'<a href="{link}">Farm auf vfat ansehen</a>')
    r = api("sendMessage", {"chat_id": chat, "text": "\n".join(z), "parse_mode": "HTML", "disable_web_page_preview": True,
                            "reply_markup": {"inline_keyboard": [[
                                {"text": "✅ Ja, umsteigen", "callback_data": f"ja|{k}"},
                                {"text": "❌ Nein", "callback_data": "nein|hx"}]]}})
    return bool(r and r.get("ok"))
