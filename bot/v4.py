"""Uniswap V4 direkt am Vertrag (02.12.2026, fuer Hype-Farmen auf Elysium).

Adressen aus Uniswaps eigener Liste (github.com/Uniswap/contracts, deployments/99901.md):
PoolManager, PositionManager, StateView, V4Quoter, Permit2, UniversalRouter 2.2.0.
Strukturen geprueft gegen v4-periphery (Commit a7af5b3, den UniversalRouter 2.2.0 einbindet):
  ExactInputSingleParams = (PoolKey, bool zeroForOne, uint128 amountIn, uint128 amountOutMinimum,
                            uint256 minHopPriceX36, bytes hookData)
  Actions: MINT_POSITION 0x02, BURN_POSITION 0x03, SWAP_EXACT_IN_SINGLE 0x06, SETTLE_ALL 0x0c,
           SETTLE_PAIR 0x0d, TAKE_ALL 0x0f, TAKE_PAIR 0x11, SWEEP 0x14; UniversalRouter V4_SWAP 0x10.
Native Waehrung (HYPE) ist Adresse 0x0.
"""
import math
import time

from eth_abi import encode, decode
from eth_utils import keccak

NULL = "0x" + "0" * 40
MAX = (1 << 256) - 1
Q96 = 1 << 96

ADR = {
    "Elysium": {
        "pool_manager": "0xe2e105d3f7209a9da11f83ccf3e7398a753823f1",
        "position_manager": "0x1d1c51b9d07fd27d36412a2b66cc23d19eb3e518",
        "state_view": "0x27ed73ae0652fdcf71d6793412a7525f32be9dfe",
        "quoter": "0x379f556c5a748bd7cc9baf0f7a344094ac1814f5",
        "permit2": "0x000000000022d473030f116ddee9f6b43ac78ba3",
        "router": "0x1b341fdd55d56f8e08409a2c25ddfad93eb03c1a",
    },
}

POOLKEY = "(address,address,uint24,int24,address)"


def sel(sig):
    return keccak(text=sig)[:4]


def _hex(b):
    return "0x" + b.hex()


def call(chain, ziel, sig, typen, werte, rueck):
    roh = chain.call(ziel, _hex(sel(sig) + encode(typen, werte)))
    if not roh or roh == "0x":
        raise RuntimeError(f"{sig}: leere Antwort")
    return decode(rueck, bytes.fromhex(roh[2:]))


def pool_id(key):
    return _hex(keccak(encode([POOLKEY], [tuple(key)])))


def poolkey_lesen(chain, a, pid):
    """PoolKey aus dem PositionManager (poolKeys(bytes25)). Gibt (c0, c1, fee, tickSpacing, hooks) oder None."""
    b25 = bytes.fromhex(pid[2:])[:25]
    k = call(chain, a["position_manager"], "poolKeys(bytes25)", ["bytes25"], [b25],
             ["address", "address", "uint24", "int24", "address"])
    key = (k[0].lower(), k[1].lower(), k[2], k[3], k[4].lower())
    if key[3] == 0 or pool_id(key).lower() != pid.lower():
        return None
    return key


def slot0(chain, a, pid):
    s = call(chain, a["state_view"], "getSlot0(bytes32)", ["bytes32"], [bytes.fromhex(pid[2:])],
             ["uint160", "int24", "uint24", "uint24"])
    return {"sqrtp": s[0], "tick": s[1], "lp_fee": s[3]}


def liquiditaet_pool(chain, a, pid):
    return call(chain, a["state_view"], "getLiquidity(bytes32)", ["bytes32"], [bytes.fromhex(pid[2:])], ["uint128"])[0]


def quote(chain, a, key, null_fuer_eins, menge):
    """Erwartete Ausgabe fuer einen Tausch im Pool (V4Quoter.quoteExactInputSingle)."""
    r = call(chain, a["quoter"], f"quoteExactInputSingle(({POOLKEY},bool,uint128,bytes))",
             [f"({POOLKEY},bool,uint128,bytes)"], [(tuple(key), null_fuer_eins, int(menge), b"")],
             ["uint256", "uint256"])
    return r[0]


def sqrt_bei_tick(t):
    return int(math.sqrt(1.0001 ** t) * Q96)


def bereich(tick, spacing, prozent):
    """Ticks fuer +-prozent um den aktuellen Kurs, auf das Raster des Pools gerundet."""
    d_unten = math.log(1 - prozent / 100) / math.log(1.0001)
    d_oben = math.log(1 + prozent / 100) / math.log(1.0001)
    unten = math.floor((tick + d_unten) / spacing) * spacing
    oben = math.ceil((tick + d_oben) / spacing) * spacing
    return unten, oben


def anteil_eins(sqrtp, unten, oben):
    """Wertanteil von currency1 in einer Position (0..1) beim aktuellen Kurs."""
    sa, sb, sp = sqrt_bei_tick(unten), sqrt_bei_tick(oben), sqrtp
    sp = min(max(sp, sa), sb)
    a0 = Q96 * (sb - sp) / (sp * sb)          # currency0 je Einheit L
    a1 = (sp - sa) / Q96                       # currency1 je Einheit L
    p = (sqrtp / Q96) ** 2                     # currency1 je currency0
    w0, w1 = a0 * p, a1
    return w1 / (w0 + w1) if (w0 + w1) > 0 else 0.5


def liquiditaet_aus_mengen(sqrtp, unten, oben, m0, m1):
    sa, sb, sp = sqrt_bei_tick(unten), sqrt_bei_tick(oben), sqrtp
    if sp <= sa:
        return m0 * sa * sb // (Q96 * (sb - sa))
    if sp >= sb:
        return m1 * Q96 // (sb - sa)
    l0 = m0 * sp * sb // (Q96 * (sb - sp))
    l1 = m1 * Q96 // (sp - sa)
    return min(l0, l1)


# ---------- Transaktionen (w = ausfuehrung.Wallet auf der Chain) ----------

def freigaben(w, a, token, spender):
    """ERC20 -> Permit2 (unbegrenzt) und Permit2 -> spender. Bei nativer Waehrung nichts."""
    if token == NULL:
        return
    hat = decode(["uint256"], bytes.fromhex(w.chain.call(token, _hex(sel("allowance(address,address)") + encode(
        ["address", "address"], [w.adr, a["permit2"]])))[2:]))[0]
    if hat < (1 << 200):
        w.senden(token, _hex(sel("approve(address,uint256)") + encode(["address", "uint256"], [a["permit2"], MAX])),
                 was=f"Freigabe Permit2 {token[:8]}")
    p = call(w.chain, a["permit2"], "allowance(address,address,address)", ["address", "address", "address"],
             [w.adr, token, spender], ["uint160", "uint48", "uint48"])
    if p[0] < (1 << 150) or p[1] < time.time() + 86400 * 30:
        w.senden(a["permit2"], _hex(sel("approve(address,address,uint160,uint48)") + encode(
            ["address", "address", "uint160", "uint48"], [token, spender, (1 << 160) - 1, (1 << 48) - 1])),
            was=f"Permit2 für {spender[:8]}")


def bestand(w, token):
    if token == NULL:
        return w.eth()
    return w.bestand(token)


def tauschen(w, a, key, null_fuer_eins, menge, min_raus, was):
    """Tausch im V4-Pool ueber den UniversalRouter (V4_SWAP: SWAP_EXACT_IN_SINGLE, SETTLE_ALL, TAKE_ALL)."""
    rein = key[0] if null_fuer_eins else key[1]
    raus = key[1] if null_fuer_eins else key[0]
    freigaben(w, a, rein, a["router"])
    aktionen = bytes([0x06, 0x0c, 0x0f])
    params = [
        encode([f"({POOLKEY},bool,uint128,uint128,uint256,bytes)"],
               [(tuple(key), null_fuer_eins, int(menge), int(min_raus), 0, b"")]),
        encode(["address", "uint256"], [rein, int(menge)]),
        encode(["address", "uint256"], [raus, int(min_raus)]),
    ]
    eingabe = encode(["bytes", "bytes[]"], [aktionen, params])
    daten = sel("execute(bytes,bytes[],uint256)") + encode(["bytes", "bytes[]", "uint256"],
                                                          [bytes([0x10]), [eingabe], int(time.time()) + 600])
    vorher = bestand(w, raus)
    w.senden(a["router"], _hex(daten), wert=int(menge) if rein == NULL else 0, was=was)
    return bestand(w, raus) - vorher


def naechste_token_id(w, a):
    return call(w.chain, a["position_manager"], "nextTokenId()", [], [], ["uint256"])[0]


def praegen(w, a, key, unten, oben, m0, m1, sqrtp):
    """Position anlegen (MINT_POSITION + SETTLE_PAIR [+ SWEEP bei nativer Waehrung]). Gibt token_id zurueck."""
    for t in (key[0], key[1]):
        freigaben(w, a, t, a["position_manager"])
    liq = liquiditaet_aus_mengen(sqrtp, unten, oben, m0, m1) * 97 // 100
    if liq <= 0:
        raise RuntimeError("Hype: Liquidität 0 berechnet")
    aktionen = [0x02, 0x0d]
    params = [
        encode([POOLKEY, "int24", "int24", "uint256", "uint128", "uint128", "address", "bytes"],
               [tuple(key), unten, oben, liq, int(m0), int(m1), w.adr, b""]),
        encode(["address", "address"], [key[0], key[1]]),
    ]
    if key[0] == NULL:
        aktionen.append(0x14)
        params.append(encode(["address", "address"], [NULL, w.adr]))
    unlock = encode(["bytes", "bytes[]"], [bytes(aktionen), params])
    tid = naechste_token_id(w, a)
    daten = sel("modifyLiquidities(bytes,uint256)") + encode(["bytes", "uint256"], [unlock, int(time.time()) + 600])
    w.senden(a["position_manager"], _hex(daten), wert=int(m0) if key[0] == NULL else 0, was="Hype: Position anlegen")
    besitzer = call(w.chain, a["position_manager"], "ownerOf(uint256)", ["uint256"], [tid], ["address"])[0].lower()
    if besitzer != w.adr:
        raise RuntimeError(f"Hype: Position {tid} gehört nicht dem Bot")
    return tid, liq


def verbrennen(w, a, key, tid):
    """Position ganz aufloesen samt Gebuehren (BURN_POSITION + TAKE_PAIR an den Bot)."""
    params = [encode(["uint256", "uint128", "uint128", "bytes"], [tid, 0, 0, b""]),
              encode(["address", "address", "address"], [key[0], key[1], w.adr])]
    unlock = encode(["bytes", "bytes[]"], [bytes([0x03, 0x11]), params])
    daten = sel("modifyLiquidities(bytes,uint256)") + encode(["bytes", "uint256"], [unlock, int(time.time()) + 600])
    w.senden(a["position_manager"], _hex(daten), was="Hype: Position auflösen")
