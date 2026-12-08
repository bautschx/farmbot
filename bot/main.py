"""Einstieg fuer den Farm-Bot.

  python bot/main.py diagnose   prueft Knoten, Multicall und jeden DEX-Vertrag
  python bot/main.py scan       Farm-Jagd, schreibt docs/data/*.json fuers Dashboard
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from rpc import Chain, aufruf, als_int, als_adr, MULTICALL3, RPCFehler  # noqa: E402
import scanner  # noqa: E402
import simulation  # noqa: E402
import dexsuche  # noqa: E402
import erkunden  # noqa: E402
import gebuehren  # noqa: E402
import fruehwarnung  # noqa: E402
import chainradar  # noqa: E402
import merkl  # noqa: E402
import links  # noqa: E402
import handposition  # noqa: E402

WURZEL = os.path.dirname(HIER)
DATEN = os.path.join(WURZEL, "docs", "data")


def laden(pfad, standard):
    try:
        with open(pfad) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return standard


def speichern(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w") as f:
        json.dump(inhalt, f, ensure_ascii=False, separators=(",", ":"))


NUR_WICHTIG = False  # Stefan 19.11.2026: nur noch Bot-Wallet-Meldungen und Ausnahme-Farmen


def telegram(text, wichtig=False):
    """Schickt eine Nachricht. Rueckgabe True, wenn Telegram sie angenommen hat.
    Ist NUR_WICHTIG gesetzt, gehen nur Nachrichten mit wichtig=True raus (der Rest landet im Protokoll)."""
    if NUR_WICHTIG and not wichtig:
        print("Telegram (nicht gesendet, nur Protokoll):", text[:200].replace("\n", " | "))
        return True
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram: Geheimnisse fehlen")
        return False
    daten = json.dumps({"chat_id": chat, "text": text, "parse_mode": "HTML",
                        "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=daten,
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            ok = json.loads(r.read()).get("ok", False)
        print("Telegram:", "gesendet" if ok else "abgelehnt")
        return ok
    except urllib.error.HTTPError as e:
        try:
            grund = json.loads(e.read()).get("description", "")
        except Exception:
            grund = ""
        print("Telegram fehlgeschlagen:", e.code, grund)
        return False
    except Exception as e:
        print("Telegram fehlgeschlagen:", e)
        return False


def warnen(cache, schluessel, text, pause_h=12):
    """Warnung per Telegram; dieselbe (schluessel) hoechstens alle pause_h Stunden, damit ein Fehler,
    der bei jedem Lauf wieder auftritt, nicht alle 30 Minuten gemeldet wird."""
    gemeldet = cache.setdefault("warnungen", {})
    if time.time() - gemeldet.get(schluessel, 0) < pause_h * 3600:
        print("Warnung (schon gemeldet):", text[:200])
        return False
    if telegram(text, wichtig=True):
        gemeldet[schluessel] = int(time.time())
        return True
    return False


def diagnose(konfig):
    S = scanner.S
    for name, cfg in konfig["chains"].items():
        chain = Chain(name, cfg["rpc"], cfg["id"])
        print(f"\n=== {name} ===")
        for url in cfg["rpc"]:
            c = Chain(name, [url], cfg["id"])
            try:
                print(f"  Knoten {url}: Block {c.block()}")
            except RPCFehler as e:
                print(f"  Knoten {url}: FEHLER {str(e)[:120]}")
        try:
            print("  Multicall3 vorhanden:", chain.code_da(MULTICALL3))
        except RPCFehler as e:
            print("  Multicall3: FEHLER", str(e)[:120])
        for dex in cfg["dexe"]:
            p = dex["seed_pool"]
            print(f"  -- {dex['name']} ({dex['typ']}) Pool {p}")
            for f in ("factory", "gauge", "stakedLiquidity", "fee", "tickSpacing",
                      "rewardGrowthGlobalX128", "lastUpdated"):
                try:
                    r = chain.call(p, aufruf(S[f]))
                    zeig = als_adr(r) if f in ("factory", "gauge") else \
                        ("vorhanden" if f == "rewardGrowthGlobalX128" else als_int(r, 0, signed=(f == "tickSpacing")))
                    print(f"     {f}: {zeig}")
                    if f == "factory":
                        n = als_int(chain.call(als_adr(r), aufruf(S["allPoolsLength"])))
                        print(f"     factory.allPoolsLength: {n}")
                except RPCFehler as e:
                    print(f"     {f}: FEHLER {str(e)[:100]}")


def scan(konfig):
    links.einrichten(konfig)
    cache = laden(os.path.join(HIER, "cache.json"), {})
    verlauf = laden(os.path.join(DATEN, "verlauf.json"), {})
    # Stefans eigene Positionen (vfat/Sickle, 07.12.2026): Vorschlaege nur, wenn ein Umstieg deutlich lohnt
    hcfg = konfig.get("hand_position") or {}
    hand, alle_pos = [], []
    wz_frueh = laden(os.path.join(DATEN, "bot_wallet.json"), {})
    hype_laeuft = (wz_frueh.get("hype") or {})
    if hcfg.get("aktiv"):
        try:
            alle_pos = handposition.laden(hcfg, cache)
            # die eigene Hype-Position des Bots (vfat, 08.12.2026) ist nicht Stefans Farm
            hand = [p for p in alle_pos if not (hype_laeuft.get("art") == "vfat" and p["chain_id"] == hype_laeuft.get("chain_id")
                                                 and p.get("pool_id") == hype_laeuft.get("pool_id"))]
            text = handposition.neue_melden(hand, cache)
            if hype_laeuft.get("hand"):
                text = None  # Stefans Farm wird gerade vom Bot geschlossen, keine Meldung
            if text:
                telegram(text, wichtig=True)
            speichern(os.path.join(DATEN, "handposition.json"),
                      {"stand": time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime()), "positionen": hand,
                       "fehler": cache["hand_position"].get("fehler")})
            print("Hand-Position:", [(p["paar"], p["chain"], p["wert_usd"], p.get("apr")) for p in hand])
        except Exception as e:
            print("Hand-Position fehlgeschlagen:", e)
    start = time.time()
    daten = scanner.scannen(konfig, cache, verlauf)
    daten["dauer_s"] = round(time.time() - start, 1)
    # Fruehwarnung: frische Farmen markieren und sofort melden
    try:
        frisch = fruehwarnung.farmen_pruefen(daten, cache)
        if frisch and telegram(fruehwarnung.farmen_nachricht(frisch)):
            st = cache["fruehwarnung"]
            st["gemeldet"] = sorted(set(st.get("gemeldet", [])) | {f["gauge"] for f in frisch})
    except Exception as e:
        print("Fruehwarnung Farmen fehlgeschlagen:", e)
    speichern(os.path.join(DATEN, "farmen.json"), daten)
    speichern(os.path.join(DATEN, "verlauf.json"), verlauf)

    # neue Farmen, die alle Regeln erfuellen, einmal melden (eine Sammelnachricht je Lauf).
    # Version 2: Meldeliste neu, weil die ersten Laeufe ein zu kurzes Messfenster hatten.
    if cache.get("gemeldet_version") != 2:
        cache["gemeldet"], cache["gemeldet_version"] = [], 2
    gemeldet = set(cache.get("gemeldet", []))
    neu = [f for f in daten["farmen"] if f["alle_regeln_ok"] and f["gauge"] not in gemeldet]
    grenze_aus = (konfig.get("meldungen") or {}).get("ausnahme_apr")
    if NUR_WICHTIG and grenze_aus:
        gemeldet.update(f["gauge"] for f in neu if (f.get("apr") or 0) < grenze_aus)
        # Base/Aero-Farmen fragt die Bot-Wallet selbst mit Ja/Nein-Knopf (rueckfrage.py)
        neu = [f for f in neu if (f.get("apr") or 0) >= grenze_aus
               and not (f["chain"] == "Base" and f["dex"] == "Aero")]
    if neu and hand:
        lohnend = []
        for f in neu:
            ok, grund = handposition.lohnt(hand, f.get("apr"), f["chain"], f.get("gebuehr_prozent"), hcfg, f.get("pool"))
            print("Umstieg", f["paar"], "lohnt" if ok else "lohnt nicht", grund)
            if ok:
                lohnend.append(f)  # die anderen bleiben ungemeldet und werden beim naechsten Lauf neu verglichen
        neu = lohnend
    if neu:
        zeilen = [f"• {f['chain']} · {f['dex']} · <b>{f['paar']}</b>: {f['apr']} % "
                  f"(±{f['bereich_prozent']} %), {f['ertrag_tag_usd']} $/Tag, Belohnung {f['belohnung']}"
                  + (("\n" + links.fuer_farm(f)) if links.fuer_farm(f) else "")
                  for f in neu[:10]]
        mehr = f"\n… und {len(neu) - 10} weitere" if len(neu) > 10 else ""
        kopf = (f"🚀 <b>Außergewöhnliche Farm(en) ab {grenze_aus} % APR</b>" if NUR_WICHTIG and grenze_aus
                else f"🌾 <b>{len(neu)} neue Farm(en) bestehen alle Regeln</b>")
        text = (kopf + "\n" + "\n".join(zeilen) + mehr +
                "\n\nDashboard: https://bautschx.github.io/farmbot/")
        if telegram(text, wichtig=True):
            gemeldet.update(f["gauge"] for f in neu)
    cache["gemeldet"] = sorted(gemeldet)

    # Neue DEXe auf unseren Chains suchen (DefiLlama, einmal am Tag)
    if konfig.get("dexsuche"):
        try:
            neue_dexe, alle = dexsuche.suchen(konfig["dexsuche"], cache)
            if alle is not None:
                speichern(os.path.join(DATEN, "neue_dexe.json"),
                          {"stand": time.strftime("%d.%m.%Y %H:%M", time.gmtime()), "dexe": alle})
            if neue_dexe and telegram(dexsuche.nachricht(neue_dexe)):
                dexsuche.als_gemeldet(cache, neue_dexe)
        except Exception as e:  # die Farm-Jagd darf daran nie scheitern
            print("DEX-Suche fehlgeschlagen:", e)
    # Gebuehren-Ertrag von Pools ohne Farm (z. B. RamsesX Robinhood)
    if konfig.get("gebuehren"):
        try:
            gb = gebuehren.messen(konfig["gebuehren"], cache)
            speichern(os.path.join(DATEN, "gebuehren.json"),
                      {"stand": time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime()), "pools": gb})
            grenze = konfig["gebuehren"].get("melde_apr_ab", 500)
            gute = [x for x in gb if not x.get("vorlaeufig") and (x.get("apr_4") or 0) >= grenze]
            st = cache["gebuehren"]
            if gute and time.time() - st.get("gemeldet_ts", 0) > 20 * 3600:
                zeilen = [f"• {x['chain']} · {x['dex']} · <b>{x['name']}</b>: ±2 % {x['apr_2']} %, "
                          f"±4 % {x['apr_4']} %, ±8 % {x['apr_8']} % (Kurs 24 h {x.get('preis_aenderung_prozent')} %)"
                          + (("\n" + links.zeile(x["chain"], pool=x.get("pool"))) if links.zeile(x["chain"], pool=x.get("pool")) else "")
                          for x in gute[:10]]
                if telegram("💸 <b>Gebühren-Pools über " + str(grenze) + " % (±4 %, letzte 24 h)</b>\n"
                            + "\n".join(zeilen) + "\n\nNur Handelsgebühren, kein Belohnungs-Token. "
                            "Gilt nur, solange der Kurs im Bereich bleibt."):
                    st["gemeldet_ts"] = time.time()
        except Exception as e:
            print("Gebuehren-Messung fehlgeschlagen:", e)

    # Chain-Radar: wachsende Chains und kleine DEXe mit hoher Belohnung (DefiLlama, einmal am Tag)
    if konfig.get("chainradar"):
        try:
            erg = chainradar.laufen(konfig["chainradar"], cache)
            if erg is not None:
                speichern(os.path.join(DATEN, "chainradar.json"), erg)
                if erg["neu"] and telegram(chainradar.nachricht(erg)):
                    chainradar.als_gemeldet(cache, erg["neu"])
                # Stefan 02.12.2026: stark wachsende Chain immer melden (Elysium war +1.468 % und keiner sagte es),
                # je Chain hoechstens einmal in 7 Tagen
                grenze = konfig["chainradar"].get("melden_ab_wachstum_prozent", 100)
                ch_gem = cache.setdefault("chainradar_gemeldet", {})
                heiss = [c for c in erg["chains"] if c["chain"] in erg["wachsend"]
                         and c.get("wachstum_prozent", 0) >= grenze and time.time() - ch_gem.get(c["chain"], 0) > 7 * 86400]
                if heiss and telegram("🌋 <b>Chain wird heiß</b> (DEX-Volumen 7 Tage zur Vorwoche)\n" + "\n".join(
                        f"• <b>{c['chain']}</b> {c['wachstum_prozent']:+.0f} % ({round(c['vol7t'] / 1e6)} Mio. $)" for c in heiss)):
                    for c in heiss:
                        ch_gem[c["chain"]] = int(time.time())
        except Exception as e:
            print("Chain-Radar fehlgeschlagen:", e)

    # Hype-Farmen (Stefan 02.12.2026): sehr hohe APR, junger Pool, Token steigt -> nur melden
    if konfig.get("hype", {}).get("aktiv"):
        try:
            import hype
            treffer, uebersicht = hype.laufen(konfig["hype"], cache)
            gesendet = False
            if hand:  # nur Farmen, bei denen sich ein Umstieg von Stefans Farm lohnt
                bleiben = []
                for t in treffer:
                    pid = t["id"].split("poolId=")[1].split(":")[0] if "poolId=" in t["id"] else None
                    geb = t["gebuehr"] / 10000 if isinstance(t.get("gebuehr"), (int, float)) else None
                    ok, grund = handposition.lohnt(hand, t["apr"], t["chain"], geb, hcfg, pid or None)
                    print("Umstieg Hype", t["paar"], "lohnt" if ok else "lohnt nicht", grund)
                    if ok:
                        t["umstieg"] = grund
                        bleiben.append(t)
                treffer = bleiben
                uebersicht["hand_gefiltert"] = True
            if konfig.get("hype_handel", {}).get("aktiv"):
                import hype_handel
                try:  # Elysium-Kandidaten am Vertrag pruefen (nur lesen); treffer sind dieselben Eintraege
                    liste = [k for k in uebersicht["kandidaten"] if k["chain"] == "Elysium"][:8]
                    hype_handel.pruefen(konfig, liste + [t for t in treffer if not any(t is k for k in liste)])
                except Exception as ex:
                    print("Hype-Prüfung:", ex)
                try:
                    uebersicht["probe"] = hype_handel.probe(konfig, konfig["echt"]["bot_adresse"], cache)
                except Exception as ex:
                    print("Hype-Probe:", ex)
            hc_cfg = konfig.get("hype_handel") or {}
            if treffer and hc_cfg.get("aktiv") and hc_cfg.get("art") == "vfat" and not hype_laeuft:
                # Stefan 08.12.2026: Ja-Knopf auf jeder freigegebenen Chain, auch aus seiner eigenen Farm heraus
                import rueckfrage
                import hype_vfat
                try:
                    gesendet = hype_vfat.fragen_senden(treffer, cache, rueckfrage._api,
                                                       os.environ.get("TELEGRAM_CHAT_ID", "").strip(), hand, hc_cfg,
                                                       konfig["echt"]["bot_adresse"],
                                                       konfig["echt"]["relay_ziele"] + hc_cfg.get("relay_ziele", []))
                except Exception as ex:
                    print("Hype-Knöpfe (vfat) fehlgeschlagen:", ex)
            elif treffer and hc_cfg.get("aktiv") and not hand and not hype_laeuft:
                # Stefan 02.12.2026: bei Hype-Farmen fragen, ob der Bot einsteigen soll (Knopf je Farm + Empfehlung)
                import rueckfrage
                try:
                    gesendet = hype_handel.fragen_senden(treffer, hype.nachricht(treffer, mit_knopf=True), cache, rueckfrage._api,
                                                         os.environ.get("TELEGRAM_CHAT_ID", "").strip())
                except Exception as ex:
                    print("Hype-Knöpfe fehlgeschlagen:", ex)
            if treffer and not gesendet:
                text = hype.nachricht(treffer)
                if hand:  # Geld steckt in Stefans Farm: Hinweis ohne Knopf, umsteigen macht er selbst ueber vfat
                    text = text.replace(" (nur Meldung, der Bot steigt nicht ein)", ": Umstieg lohnt sich") + "\n\n" + \
                        "\n".join(f"• {t['paar']}: {t['umstieg']}" for t in treffer if t.get("umstieg")) + \
                        "\n\nKein Ja-Knopf: Das Geld steckt in deiner Farm (vfat), die der Bot nicht selbst schließt, " \
                        "und selbst einsteigen kann er nur auf Elysium. Umsteigen bitte selbst über den vfat-Link."
                gesendet = telegram(text, wichtig=True)
            if gesendet:
                hype.als_gemeldet(cache, treffer)
            speichern(os.path.join(DATEN, "hype.json"), uebersicht)
        except Exception as e:
            print("Hype-Meldung fehlgeschlagen:", e)

    # Merkl: neue Belohnungs-Kampagnen auf unseren Chains (alle 3 h)
    if konfig.get("merkl"):
        try:
            mk = merkl.laufen(konfig["merkl"], cache,
                             rpcs={n: c["rpc"] for n, c in konfig["chains"].items() if isinstance(c, dict) and c.get("rpc")})
            if mk is not None:
                speichern(os.path.join(DATEN, "merkl.json"), mk)
                if mk["neu"] and telegram(merkl.nachricht(mk["neu"])):
                    merkl.als_gemeldet(cache, mk["neu"])
        except Exception as e:
            print("Merkl fehlgeschlagen:", e)

    # Fruehwarnung: neue Pools mit viel Handel (alle DEXe), unbekannte DEXe gleich erkunden
    if konfig.get("fruehwarnung"):
        try:
            fw = konfig["fruehwarnung"]
            treffer, kand = fruehwarnung.pools_pruefen(fw, cache, set(fw.get("bekannte_dexe", [])))
            if treffer:
                speichern(os.path.join(DATEN, "neue_pools.json"),
                          {"stand": time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime()), "pools": treffer})
                telegram(fruehwarnung.pools_nachricht(treffer))
            auto = cache["fruehwarnung"].setdefault("auto_kandidaten", [])
            for t in kand:
                auto.append({"dex": f"auto: {t['dex']}", "chain": t["chain"], "id": t["id"],
                             "rpc": t["rpc"], "pools": [t["pool"]]})
            cache["fruehwarnung"]["auto_kandidaten"] = auto[-15:]
        except Exception as e:
            print("Fruehwarnung Pools fehlgeschlagen:", e)

    # Kandidaten-DEXe am Vertrag erkunden (nur wenn sich die Liste geaendert hat)
    if konfig.get("erkunden"):
        konfig["erkunden"] = {**konfig["erkunden"], "kandidaten": konfig["erkunden"]["kandidaten"]
                              + cache.get("fruehwarnung", {}).get("auto_kandidaten", [])}
        try:
            erk = erkunden.laufen(konfig["erkunden"], cache)
            if erk is not None:
                speichern(os.path.join(DATEN, "erkundung.json"), erk)
        except Exception as e:
            print("Erkundung fehlgeschlagen:", e)
    speichern(os.path.join(HIER, "cache.json"), cache)

    # Simulation (Papierhandel) mit den Daten dieses Laufs weiterrechnen
    if konfig.get("simulation") and konfig["simulation"].get("aktiv", True):
        pfad = os.path.join(DATEN, "simulation.json")
        zustand = laden(pfad, {})
        ereignisse = simulation.laufen(daten, konfig, zustand)
        speichern(pfad, zustand)
        if ereignisse:
            telegram("\n".join(ereignisse) + "\n\nDashboard: https://bautschx.github.io/farmbot/")
        print("Simulation:", zustand.get("kennzahlen"))

    # Echt-Strategie (18.11.2026): genau die Regeln, nach denen die Bot-Wallet handeln soll,
    # zuerst als Trockenlauf. Eine Farm, ganzer Topf minus Gasreserve, Warteregel, Paarfilter.
    profil = konfig.get("echt")
    if profil:
        import paarfilter
        import ausfuehrung
        top = paarfilter.top_liste(cache, profil["strategie"]["top_n"])
        try:
            paarfilter.NAMEN = ausfuehrung.token_namen(konfig, daten, cache)
        except Exception as ex:
            print("Token-Namen:", ex)
        pfad = os.path.join(DATEN, "echt.json")
        zustand = laden(pfad, {})
        import rueckfrage
        if profil.get("live"):
            try:
                print("Rückfrage-Antworten:", rueckfrage.antworten_holen(cache, zustand))
            except Exception as ex:
                print("Rückfrage-Antworten fehlgeschlagen:", ex)
            rueckfrage.abgelaufene_melden(zustand, lambda t: telegram(t, wichtig=True))
        # Merkl-Kampagnen auf Beefy-Tresoren als zusaetzliche Farmen (nur fuer die Bot-Wallet)
        daten_echt = daten
        try:
            import merkl_farmen
            tresore = merkl_farmen.erzeugen(daten, konfig, cache, top)
            daten_echt = {**daten, "farmen": daten["farmen"] + tresore}
            zustand["tresore"] = [{k: t.get(k) for k in ("chain", "paar", "pool", "apr", "tvl_usd", "alle_regeln_ok",
                                                          "pruefung", "merkl")} for t in tresore]
            print("Merkl-Tresore:", [(t["paar"], t["apr"], t["alle_regeln_ok"]) for t in tresore])
        except Exception as ex:
            print("Merkl-Tresore fehlgeschlagen:", ex)
        import glaettung
        daten_echt = glaettung.anwenden(daten_echt, zustand, profil["strategie"]["chains"],
                                           profil["strategie"].get("einstieg_glaettung", True))
        import netto
        try:
            netto.kerzen_ergaenzen(daten_echt, cache, profil["strategie"]["chains"],
                                   profil.get("rueckfrage", {}).get("puffer_ab_apr", 900))
        except Exception as ex:
            print("Kerzen fehlgeschlagen:", ex)
        # Aktien-Token: solange die US-Boerse offen ist, zaehlt die Schwankung der Handelszeit (22.11.2026).
        # Der Stand je Token liegt in docs/data/handelszeit.json und wird bei jedem Lauf fortgeschrieben.
        hz_cfg = profil["strategie"].get("handelszeit") or {}
        if hz_cfg.get("aktiv"):
            try:
                import handelszeit
                hz_pfad = os.path.join(DATEN, "handelszeit.json")
                hz = laden(hz_pfad, {})
                dollar_sets = {c: set(v["dollar"]) for c, v in konfig["chains"].items()}
                handelszeit.fortschreiben(hz, daten_echt, dollar_sets, profil["strategie"]["chains"])
                daten_echt = handelszeit.anwenden(daten_echt, hz, dollar_sets, profil["strategie"]["chains"],
                                                  hz_cfg.get("vorlauf_min", 60))
                speichern(hz_pfad, hz)
                zustand["handelszeit"] = hz.get("stand")
            except Exception as ex:
                zustand["handelszeit"] = {"fehler": str(ex)[:200], "zeit": daten["zeit"]}
                print("Handelszeit fehlgeschlagen:", ex)
                warnen(cache, "handelszeit", "⚠️ Farmbot: Die Schwankung der US-Handelszeit konnte nicht berechnet "
                       f"werden ({str(ex)[:150]}). Aktien-Farmen werden so lange wie früher bewertet.")
        daten_echt = netto.anwenden(daten_echt)
        # Hype-Position (Stefan 02.12.2026): solange sie laeuft oder freigegeben ist, ruht die normale Strategie.
        # Die normale Farm wird verlassen (Soll leer), Simulation und Rueckfragen pausieren.
        import hype_handel
        wpfad = os.path.join(DATEN, "bot_wallet.json")
        wzustand = laden(wpfad, {})
        hype_an = profil.get("live") and konfig.get("hype_handel", {}).get("aktiv") and hype_handel.aktiv(wzustand, zustand)
        # Stefan hat das Geld der Bot-Wallet selbst in eine Farm gesteckt (vfat/Sickle) und der Bot hat keine
        # eigene Position: dann ruht die normale Strategie, statt mit leerer Wallet einsteigen zu wollen.
        hand_pause = bool(profil.get("live") and hand and not wzustand.get("position") and not hype_an)
        if hand_pause:
            zustand["offen"] = []
            zustand["hand_pause"] = [p["paar"] + " · " + p["chain"] for p in hand]
            ereignisse = []
            print("Hand-Position aktiv: normale Strategie pausiert")
        elif hype_an:
            zustand["offen"] = []
            zustand["hype_pause"] = True
            ereignisse = []
            print("Hype aktiv: normale Strategie pausiert")
        else:
            zustand.pop("hype_pause", None)
            zustand.pop("hand_pause", None)
            ereignisse = simulation.laufen(daten_echt, konfig, zustand, profil=profil, top=top)
        if profil.get("live"):
            for x in ereignisse:
                if x.startswith("📈"):
                    telegram(x, wichtig=True)
        if profil.get("live") and not hype_an:
            try:
                rueckfrage.fragen(daten_echt, konfig, cache, zustand, top, hand=hand)
            except Exception as ex:
                print("Rückfrage fehlgeschlagen:", ex)
        zustand["modus"] = "trocken" if not profil.get("live") else "live"
        speichern(pfad, zustand)
        speichern(os.path.join(HIER, "cache.json"), cache)
        if ereignisse and not profil.get("live"):  # im Echtbetrieb meldet die Ausfuehrung selbst
            telegram("\n".join(x.replace("🧪", "🎯 Echt-Regeln (Trockenlauf):") for x in ereignisse))
        print("Echt-Strategie:", zustand.get("kennzahlen"))

        # Bot-Wallet: echte Ausfuehrung (nur mit echt.live = true und Geheimnis BOT_KEY)
        import ausfuehrung
        schluessel = os.environ.get("BOT_KEY")
        # Hype ueber vfat (08.12.2026): Freigabe uebernehmen und Schritt fuer Schritt umsteigen
        vfat_an = False
        # Nach jedem Ja immer eine Schlussmeldung (Stefan 08.12.2026): entweder startet der Umstieg
        # (dann meldet hype_vfat "Hype rein" oder den Fehler), oder es kommt hier der Grund, warum nicht.
        fg = zustand.get("hype_freigabe") or {}
        if fg.get("art") == "vfat":
            zustand.pop("hype_freigabe", None)
            nicht = f"❌ Nicht umgestiegen in {fg.get('paar')}: "
            if not (profil.get("live") and schluessel):
                telegram(nicht + "die Bot-Wallet ist gerade nicht scharf geschaltet. Es wurde nichts bewegt.", wichtig=True)
            elif not hype_an:
                telegram(nicht + "der Hype-Handel ist ausgeschaltet. Es wurde nichts bewegt.", wichtig=True)
            elif wzustand.get("hype"):
                telegram(nicht + f"es läuft schon ein Umstieg ({(wzustand['hype'] or {}).get('paar')}). "
                         "Es wurde nichts bewegt.", wichtig=True)
            elif fg.get("bis", 0) < time.time():
                telegram(nicht + "die Freigabe ist abgelaufen. Es wurde nichts bewegt.", wichtig=True)
            else:
                import hype_vfat
                telegram(hype_vfat.starten(fg, wzustand, hand, konfig["hype_handel"].get("chains")), wichtig=True)
            speichern(pfad, zustand)
        if profil.get("live") and schluessel and hype_an:
            import hype_vfat
            vfat_an = (wzustand.get("hype") or {}).get("art") == "vfat"
            if vfat_an:
                try:
                    for m in hype_vfat.schritt(konfig, wzustand, schluessel, cache, alle_pos):
                        telegram(m, wichtig=True)
                except Exception as ex:
                    warnen(cache, "hype_vfat:" + str(ex)[:80], f"⚠️ Hype-Umstieg Fehler: {str(ex)[:300]}")
                    print("Hype-vfat Fehler:", ex)
        if profil.get("live") and schluessel and hand_pause:
            print("Bot-Wallet: nichts zu tun, das Geld steckt in Stefans Farm")
        elif profil.get("live") and schluessel:
            try:
                for m in ausfuehrung.schritt(konfig, daten_echt, zustand, cache, wzustand, schluessel):
                    telegram(m, wichtig=True)
                if hype_an and not vfat_an:
                    for m in hype_handel.schritt(konfig, zustand, wzustand, schluessel, cache):
                        telegram(m, wichtig=True)
                    speichern(pfad, zustand)
            except Exception as ex:
                wzustand.setdefault("fehler", []).append({"zeit": int(time.time()), "text": str(ex)[:300]})
                wzustand["fehler"] = wzustand["fehler"][-20:]
                # derselbe Fehler hoechstens alle 12 h (Stefan 04.12.2026: Meldung kam alle 10 min)
                warnen(cache, "wallet_fehler:" + str(ex)[:80], f"⚠️ Bot-Wallet Fehler: {str(ex)[:300]}")
                print("Bot-Wallet Fehler:", ex)
                try:  # Warnungen, die vor dem Abbruch gesammelt wurden, nicht verlieren
                    for m in ausfuehrung.warnungen_melden(wzustand):
                        telegram(m, wichtig=True)
                except Exception as ex2:
                    print("Warnungen:", ex2)
        else:
            try:
                wzustand["pruefung"] = ausfuehrung.pruefen(konfig, daten, cache, profil["bot_adresse"])
                print("Bot-Wallet Prüfung:", json.dumps(wzustand["pruefung"])[:1500])
            except Exception as ex:
                print("Bot-Wallet Prüfung fehlgeschlagen:", ex)
        if profil.get("merkl_erkunden"):
            try:
                import merkl_erkunden
                speichern(os.path.join(DATEN, "merkl_erkundung.json"),
                          merkl_erkunden.laufen(konfig, profil["merkl_erkunden"]))
            except Exception as ex:
                print("Merkl-Erkundung:", ex)
        if profil.get("dexumschau"):
            try:
                import dexumschau
                speichern(os.path.join(DATEN, "dexumschau.json"), dexumschau.laufen(cache, top))
            except Exception as ex:
                print("DEX-Umschau:", ex)
        if profil.get("erkunden_robinhood"):
            try:
                wzustand["erkundung_robinhood"] = ausfuehrung.erkunden_robinhood(konfig, daten, cache, profil["bot_adresse"])
            except Exception as ex:
                wzustand["erkundung_robinhood"] = {"fehler": str(ex)[:300]}
        speichern(wpfad, wzustand)
        speichern(os.path.join(HIER, "cache.json"), cache)

    for d in daten["dexe"]:
        print(d)
    print(f"{len(daten['farmen'])} laufende Farmen, davon "
          f"{sum(f['alle_regeln_ok'] for f in daten['farmen'])} mit allen Regeln, {daten['dauer_s']} s")


if __name__ == "__main__":
    konfig = laden(os.path.join(HIER, "config.json"), None)
    NUR_WICHTIG = bool((konfig.get("meldungen") or {}).get("nur_bot_wallet"))
    modus = sys.argv[1] if len(sys.argv) > 1 else "scan"
    if modus == "diagnose":
        diagnose(konfig)
    elif modus == "telegramtest":
        ok = telegram(wichtig=True, text="✅ <b>Farmbot ist verbunden.</b>\nAb jetzt kommen hier Meldungen zu neuen Farmen, "
                      "die alle deine Regeln bestehen.\nDashboard: https://bautschx.github.io/farmbot/")
        sys.exit(0 if ok else 1)
    else:
        scan(konfig)
