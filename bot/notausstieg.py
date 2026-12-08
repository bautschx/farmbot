"""Einmaliger Notausstieg (Stefan 04.12.2026): vfat-Position HYPE/ICE auf Elysium schliessen.

Die Position NFT 281314 liegt im vfat-Sickle 0x523491f7... (Owner = Bot-Wallet), nicht im Bot-Zustand.
Stefan hat am 04.12.2026 ~19:49 UTC freigegeben: "Ja, raus und alles in HYPE".

Ablauf: frisches Angebot von quote.vfat.io (exit-nft-to-token, Ziel natives HYPE, Slippage 3 %,
Preiseinfluss max. 5 %, von vfat simuliert), Pruefungen, Kodieren, estimateGas, senden.
Laeuft nur mit Eingabe bestaetigen=JA (Workflow notausstieg.yml).
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rpc import Chain  # noqa: E402
import ausfuehrung  # noqa: E402

CHAIN_ID = 99901
RPC = ["https://rpc.elysium.kinetiq.xyz"]
BOT = "0x228561ca396631b51b63369c882fd6c7f7f2e9fd"
SICKLE = "0x523491f7e920d4a0beb0b240c3d6521e01793011"
FARM = "0xe2e105d3f7209a9da11f83ccf3e7398a753823f1"
NFT_MANAGER = "0x1d1c51b9d07fd27d36412a2b66cc23d19eb3e518"
NFT_ID = "281314"
POOL_ID = "0xcab3f98fe9558dcf18f9f24c3b9872a466ecc2c2fb34f87c7e462792b59a142c"
NATIV = "0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
ICE = "0x49c08c6bb912f512a467a2973fb93cb2c91436de"
USDC = "0xb47c4c8f73f009cc0c0d3f92b388d13e293f0b65"
WHYPE = "0xba876237b0f021a6c6d852d6c26e107997cc5e81"
MIN_HYPE_GESAMT = 1.2  # Plausibilitaet: weniger als ~75 $ erwartet -> nicht senden
SLIPPAGE = 3
PREISEINFLUSS = 5


def angebot():
    q = {"chainId": CHAIN_ID, "walletAddress": BOT, "farmAddress": FARM, "tokenAddress": NATIV, "nftId": NFT_ID,
         "nftManagerAddress": NFT_MANAGER, "poolId": POOL_ID, "slippage": SLIPPAGE, "priceImpact": PREISEINFLUSS,
         "runValidation": "true"}
    url = "https://quote.vfat.io/v4/exit-nft-to-token?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"user-agent": "farmbot/1.0", "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def _typ(eintrag):
    t = eintrag["type"]
    if t.startswith("tuple"):
        return "(" + ",".join(_typ(c) for c in eintrag["components"]) + ")" + t[len("tuple"):]
    return t


def _wert(eintrag, v):
    t = eintrag["type"]
    if t.endswith("[]"):
        inner = dict(eintrag, type=t[:-2])
        return [_wert(inner, x) for x in v]
    if t == "tuple":
        comps = eintrag["components"]
        if isinstance(v, dict):
            return tuple(_wert(c, v[c["name"]]) for c in comps)
        return tuple(_wert(c, x) for c, x in zip(comps, v))
    if t.startswith("uint") or t.startswith("int"):
        return int(v)
    if t == "address":
        return ausfuehrung.Wallet.chain_adr(v)
    if t == "bytes" or (t.startswith("bytes") and t != "bytes"):
        return bytes.fromhex(v[2:] if v.startswith("0x") else v)
    if t == "bool":
        return bool(v)
    return v


def kodieren(d):
    from eth_abi import encode
    from eth_utils import keccak
    fn = [e for e in d["abi"] if e.get("type") == "function" and e.get("name") == d["functionName"]]
    if len(fn) != 1:
        raise RuntimeError(f"Funktion {d['functionName']} nicht eindeutig im ABI")
    fn = fn[0]
    typen = [_typ(i) for i in fn["inputs"]]
    sig = f"{fn['name']}({','.join(typen)})"
    werte = [_wert(i, a) for i, a in zip(fn["inputs"], d["args"])]
    return "0x" + keccak(text=sig)[:4].hex() + encode(typen, werte).hex()


def summe(liste, token):
    return sum(int(x["amount"]) for x in liste if x["token"]["address"].lower() == token) / 1e18


def hand_raus(modus):
    """Stefan 08.12.2026: aktuelle vfat-Farm (groesste Hand-Position) schliessen, alles in natives HYPE.
    HAND_PROBE = Angebot holen, pruefen, an der Chain simulieren. HAND_JA = senden."""
    import handposition
    import hype_vfat
    with open(os.path.join(HIER, "config.json")) as f:
        konfig = json.load(f)
    hc = konfig["hype_handel"]
    pos = [p for p in handposition.laden(konfig["hand_position"], {}) if p["chain_id"] == CHAIN_ID]
    if not pos:
        print("Keine vfat-Farm auf Elysium gefunden. Nichts getan.")
        return 1
    p = pos[0]
    print(f"Farm: {p['paar']} NFT {p['nft']}, Wert ca. {p['wert_usd']} $, im Bereich: {p['im_bereich']}")
    schluessel = os.environ["BOT_KEY"]
    log = []
    ch = Chain("Elysium", RPC, CHAIN_ID)
    w = ausfuehrung.Wallet(ch, schluessel, log, WHYPE, USDC)
    assert w.adr == BOT, "BOT_KEY gehoert nicht zur Bot-Wallet"
    q = hype_vfat._get("exit-nft-to-token", {
        "chainId": CHAIN_ID, "walletAddress": BOT, "farmAddress": p["farm"], "tokenAddress": NATIV,
        "nftId": p["nft"], "nftManagerAddress": p["nft_manager"] or NFT_MANAGER, "poolId": p["pool_id"],
        "slippage": SLIPPAGE, "priceImpact": int(os.environ.get("MAX_PREISEINFLUSS", "15")), "runValidation": "true"})
    if "data" not in q:
        print("vfat-Angebot nicht ausfuehrbar:", q.get("gasEstimateStatus"), json.dumps(q.get("failureDetails"))[:800])
        return 1
    d = q["data"]
    assert int(d["chainId"]) == CHAIN_ID and q["from"].lower() == BOT, "falsche Chain/Wallet"
    assert d["functionName"] == "exit" and int(d.get("value") or 0) == 0, "kein reiner Ausstieg"
    assert str(d["args"][0].get("tokenId")) == str(p["nft"]), "falsche Position"
    st = q["steps"]
    hype_raus = sum(summe(st.get(k, {}).get("out", []), NATIV) for k in ("withdraw", "harvest"))
    pi = hype_vfat._preiseinfluss(st)
    kurs = hype_vfat._nativ_usd(CHAIN_ID, BOT) or 0
    print(f"Angebot: {hype_raus:.4f} HYPE (ca. {hype_raus * kurs:.2f} $ bei {kurs:.2f} $/HYPE), "
          f"Preiseinfluss max. {pi:.1f} %, vfat-Status {q.get('gasEstimateStatus')}")
    daten = kodieren(d)
    ch.anfrage("eth_call", [{"from": BOT, "to": d["address"], "data": daten}, "latest"])
    print("Probelauf an der Chain ok")
    if modus != "HAND_JA":
        print("PROBE: nichts gesendet.")
        return 0
    vorher = w.eth()
    beleg = w.senden(d["address"], daten, 0, f"Ausstieg {p['paar']} in HYPE (Stefan)")
    time.sleep(3)
    print("Beleg:", beleg["transactionHash"], "HYPE vorher", vorher / 1e18, "nachher", w.eth() / 1e18)
    return 0


def main():
    modus = os.environ.get("BESTAETIGEN")
    if modus in ("HAND_PROBE", "HAND_JA"):
        return hand_raus(modus)
    if modus in ("BRUECKE", "BRUECKE_PROBE"):
        return bruecke(modus)
    if modus not in ("JA", "PROBE"):
        print("Nicht bestaetigt (bestaetigen=JA oder PROBE fehlt). Nichts gesendet.")
        return 1
    schluessel = os.environ["BOT_KEY"]
    log = []
    ch = Chain("Elysium", RPC, CHAIN_ID)
    w = ausfuehrung.Wallet(ch, schluessel, log, WHYPE, USDC)
    assert w.adr == BOT, "BOT_KEY gehoert nicht zur Bot-Wallet"

    def ice():
        return w.bestand(ICE) / 1e18

    vorher = {"hype": w.eth() / 1e18, "ice": ice()}
    print("Vorher:", vorher)

    q = angebot()
    status = q.get("gasEstimateStatus")
    if status != "success" or "data" not in q:
        print("vfat-Angebot nicht ausfuehrbar:", status, json.dumps(q.get("failureDetails"))[:800])
        return 1
    d = q["data"]
    st = q["steps"]
    # Pruefungen
    assert int(d["chainId"]) == CHAIN_ID, "falsche Chain"
    assert q["from"].lower() == BOT, "Angebot fuer andere Wallet"
    assert d["functionName"] == "exit", "keine exit-Funktion"
    assert int(d.get("value") or 0) == 0, "Transaktion will HYPE mitschicken"
    pos = d["args"][0]
    assert str(pos["tokenId"]) == NFT_ID and pos["nft"].lower() == NFT_MANAGER, "falsche Position"
    hype_raus = summe(st["withdraw"]["out"], NATIV) + summe(st["harvest"]["out"], NATIV)
    ice_raus = summe(st["withdraw"]["out"], ICE) + summe(st["harvest"]["out"], ICE)
    preise = [abs(float(s.get("priceImpact") or 0)) for s in st["withdraw"]["swaps"] + st["harvest"]["swaps"]]
    print(f"Angebot: {hype_raus:.4f} HYPE + {ice_raus:.1f} ICE, Preiseinfluss {preise}, Gas {q.get('gasEstimate')}")
    if hype_raus < MIN_HYPE_GESAMT:
        print(f"Zu wenig HYPE erwartet ({hype_raus:.4f} < {MIN_HYPE_GESAMT}). Nichts gesendet.")
        return 1
    if any(p > PREISEINFLUSS for p in preise):
        print("Preiseinfluss zu hoch. Nichts gesendet.")
        return 1
    if d.get("expiresAt") and int(d["expiresAt"]) < time.time():
        print("Angebot schon abgelaufen. Nichts gesendet.")
        return 1

    daten = kodieren(d)
    # Probelauf an der Chain (wirft bei Revert), dann senden
    ch.anfrage("eth_call", [{"from": BOT, "to": d["address"], "data": daten}, "latest"])
    gas = int(ch.anfrage("eth_estimateGas", [{"from": BOT, "to": d["address"], "data": daten}]), 16)
    print(f"Probelauf an der Chain ok, Gas {gas}, Ziel {d['address']}")
    if modus == "PROBE":
        print("PROBE: nichts gesendet.")
        return 0
    beleg = w.senden(d["address"], daten, 0, "Notausstieg HYPE/ICE (vfat-Sickle) in HYPE")
    time.sleep(3)
    nachher = {"hype": w.eth() / 1e18, "ice": ice()}
    print("Beleg:", beleg["transactionHash"], "Gas", int(beleg["gasUsed"], 16))
    print("Nachher:", nachher)
    erg = {"zeit": int(time.time()), "tx": beleg["transactionHash"], "vorher": vorher, "nachher": nachher,
           "angebot": {"hype": hype_raus, "ice": ice_raus}, "protokoll": log}
    pfad = os.path.join(os.path.dirname(HIER), "docs", "data", "notausstieg.json")
    with open(pfad, "w") as f:
        json.dump(erg, f, indent=1)
    return 0


def bruecke(modus):
    """HYPE von Elysium per Relay als ETH nach Base (Stefan-Freigabe noetig). Laesst ~1,5 $ HYPE fuers Gas."""
    import hype_handel
    with open(os.path.join(HIER, "config.json")) as f:
        konfig = json.load(f)
    hc, e = konfig["hype_handel"], konfig["echt"]
    schluessel = os.environ["BOT_KEY"]
    log = []
    we = ausfuehrung.Wallet(Chain("Elysium", RPC, CHAIN_ID), schluessel, log, WHYPE, USDC)
    ch, weth, usd = ausfuehrung._kette(konfig, "Base")
    wh = ausfuehrung.Wallet(ch, schluessel, log, weth, usd)
    assert we.adr == BOT
    q = hype_handel._relay_quote(CHAIN_ID, ch.chain_id, hype_handel.NULL, hype_handel.NULL, 10 ** 18, BOT)
    hype_usd = hype_handel._usd(q, "currencyIn")
    reserve = int(hc["gas_reserve_usd"] / hype_usd * 1e18)
    menge = we.eth() - reserve
    print(f"HYPE {we.eth()/1e18:.4f}, Kurs {hype_usd:.2f} $, Reserve {reserve/1e18:.4f}, Brücke {menge/1e18:.4f} HYPE")
    if menge <= 0:
        print("Nichts zu überbrücken.")
        return 1
    erlaubt = e["relay_ziele"] + hc.get("relay_ziele", [])
    if modus == "BRUECKE_PROBE":
        q = hype_handel._relay_quote(CHAIN_ID, ch.chain_id, hype_handel.NULL, hype_handel.NULL, menge, BOT)
        print("Angebot:", hype_handel._usd(q, "currencyIn"), "$ rein,", hype_handel._usd(q, "currencyOut"), "$ raus,",
              hype_handel._ziele(q))
        return 0
    eth_vorher = wh.eth()
    r = hype_handel.relay(we, wh, hype_handel.NULL, hype_handel.NULL, menge, erlaubt, hc["max_bruecke_prozent"],
                          "Brücke Elysium → Base (nach Notausstieg)")
    print(f"Brücke: {r[0]:.2f} $ rein, {r[1]:.2f} $ raus. ETH auf Base {eth_vorher/1e18:.6f} -> {wh.eth()/1e18:.6f}")
    print("Protokoll:", log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
