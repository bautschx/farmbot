"""Rueckfrage per Telegram-Knopf (Stefan, 19.11.2026).

Grundsaetzlich handelt der Bot allein. Nur in zwei Faellen fragt er Stefan mit Ja/Nein-Knoepfen:
  - Puffer: Farm erfuellt alles, liegt aber knapp unter der Einstiegsgrenze (z. B. 938 % statt 1.000 %).
    Gefragt wird nur, wenn die Bot-Wallet gerade in keiner Farm ist.
  - Ausnahme: jede Farm ab ausnahme_apr (3.000 %, Stefan 20.11.2026). Darueber steigt der Bot nie von selbst ein.
Antworten werden bei jedem Lauf (alle 30 min) mit getUpdates abgeholt; nur Knopfdruecke aus Stefans Chat zaehlen.
Ein "Ja" ist eine Freigabe fuer freigabe_stunden; die Strategie steigt dann im selben Lauf ein bzw. wechselt.
"""
import json
import os
import time
import urllib.request

import links


def _api(methode, daten):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    if not token:
        return None
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{methode}",
                                 data=json.dumps(daten).encode(), headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except Exception as e:
        print("Telegram", methode, "fehlgeschlagen:", e)
        return None


def antworten_holen(cache, echt_zustand):
    """Knopfdruecke abholen und als Freigaben in echt_zustand eintragen."""
    chat = str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    rf = cache.setdefault("rueckfrage", {})
    # 1) Knopfdruecke, die der Antwort-Waechter (antworten.py) im Repo abgelegt hat (seit 08.12.2026)
    ordner = os.path.join(os.path.dirname(os.path.abspath(__file__)), "knoepfe")
    updates, dateien = [], []
    for name in sorted(os.listdir(ordner)) if os.path.isdir(ordner) else []:
        if name.endswith(".json"):
            try:
                with open(os.path.join(ordner, name)) as f:
                    updates.append(json.load(f))
            except Exception as ex:
                print("Knopfdatei", name, ex)
            dateien.append(os.path.join(ordner, name))
    # 2) was noch direkt in Telegram liegt
    r = _api("getUpdates", {"offset": rf.get("offset", 0), "timeout": 0, "allowed_updates": ["callback_query"]})
    for u in (r or {}).get("result", []) if (r or {}).get("ok") else []:
        rf["offset"] = u["update_id"] + 1
        updates.append(u)
    erledigt = rf.setdefault("erledigt", [])
    ergebnis = []
    for u in sorted(updates, key=lambda x: x.get("update_id", 0)):
        if u.get("update_id") in erledigt:
            continue  # schon verarbeitet (kam auf beiden Wegen)
        erledigt.append(u.get("update_id"))
        del erledigt[:-100]
        cq = u.get("callback_query")
        if not cq:
            continue
        msg = cq.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != chat:
            continue  # nur Stefans Chat
        teile = (cq.get("data") or "").split("|")
        if len(teile) != 2 or teile[0] not in ("ja", "nein"):
            continue
        antwort, pool = teile
        frage = rf.get("offen", {}).pop(pool, None)
        if antwort == "ja" and frage and frage.get("hype"):
            # Hype-Farm (02.12.2026): Freigabe 1 h, die Ausfuehrung uebernimmt hype_handel
            echt_zustand["hype_freigabe"] = {**frage["hype"], "bis": time.time() + frage["stunden"] * 3600}
            for k in [k for k, v in rf.get("offen", {}).items() if v.get("hype")]:
                rf["offen"].pop(k, None)  # andere Hype-Knoepfe gelten nicht mehr
            text = (f"✅ Freigegeben: {frage['paar']}. Der Bot steigt um und meldet jeden Schritt."
                    if frage["hype"].get("art") == "vfat" else
                    f"✅ Freigegeben: {frage['paar']}. Der Bot verlässt die normale Farm und steigt auf Elysium ein.")
        elif antwort == "ja" and frage:
            echt_zustand.setdefault("freigaben", {})[pool] = {
                "bis": time.time() + frage["stunden"] * 3600, "paar": frage["paar"], "apr": frage["apr"]}
            text = f"✅ Freigegeben: {frage['paar']}. Der Bot steigt jetzt ein, wenn sie noch alle Regeln erfüllt."
        elif antwort == "ja":
            text = "Diese Frage ist schon abgelaufen."
        else:
            text = f"👍 Nicht eingestiegen: {frage['paar'] if frage else 'Farm'}."
        _api("answerCallbackQuery", {"callback_query_id": cq["id"], "text": text[:190]})
        _api("editMessageReplyMarkup", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                        "reply_markup": {"inline_keyboard": []}})
        _api("sendMessage", {"chat_id": msg["chat"]["id"], "text": text})
        ergebnis.append((antwort, pool))
    for d in dateien:
        os.remove(d)  # der Lauf speichert das Loeschen mit (farmbot.yml: git add -A bot/knoepfe)
    return ergebnis


def abgelaufene_melden(echt_zustand, senden):
    """Freigaben (normale Farmen), die abgelaufen sind, ohne dass der Bot eingestiegen ist: immer melden
    (Stefan 08.12.2026: nach jedem Ja soll eine Schlussmeldung kommen)."""
    fg = echt_zustand.get("freigaben") or {}
    for pool, v in list(fg.items()):
        if v.get("bis", 0) <= time.time():
            fg.pop(pool, None)
            senden(f"❌ Nicht eingestiegen: {v.get('paar', 'Farm')}. Die Farm hat in der Freigabezeit die Regeln "
                   "nicht mehr erfüllt (z. B. APR gefallen oder Paar nicht mehr erlaubt). Es wurde nichts bewegt.")


def _naechster_lauf():
    """Uhrzeit (Wien) des naechsten Laufs (alle 10 min seit 02.12.2026) plus ein paar Minuten Laufzeit."""
    import datetime
    try:
        from zoneinfo import ZoneInfo
        jetzt = datetime.datetime.now(ZoneInfo("Europe/Vienna"))
    except Exception:
        jetzt = datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    m = (jetzt.minute // 10 + 1) * 10
    n = jetzt.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(minutes=m + 5)
    return n.strftime("%H:%M")


def fragen(daten, konfig, cache, echt_zustand, top, hand=None):
    """Neue Rueckfragen stellen. Jede Farm hoechstens alle frage_pause_stunden einmal.
    hand: Stefans eigene Positionen (handposition.py, 07.12.2026). Ist eine da, wird nur gefragt, wenn sich ein
    Umstieg nach Kosten deutlich lohnt; die Nachricht kommt dann ohne Knopf (umsteigen macht Stefan ueber vfat)."""
    import paarfilter
    import handposition
    hcfg = konfig.get("hand_position") or {}
    e = konfig["echt"]
    st, rk = e["strategie"], e.get("rueckfrage", {})
    if not rk.get("aktiv"):
        return
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    rf = cache.setdefault("rueckfrage", {})
    gefragt = rf.setdefault("gefragt", {})
    offen_fragen = rf.setdefault("offen", {})
    jetzt = time.time()
    for k in [k for k, v in offen_fragen.items() if v["bis"] < jetzt]:
        del offen_fragen[k]
    position = (echt_zustand.get("offen") or [None])[0]
    if hand and not position:
        position = {"pool": hand[0].get("pool"), "paar": hand[0]["paar"] + " (deine Farm)"}
    dollar = {c: set(v["dollar"]) for c, v in konfig["chains"].items()}
    fragen_liste = []
    for f in daten["farmen"]:
        if not f.get("alle_regeln_ok") or f["chain"] not in st["chains"] or f["dex"] not in st["dexe"]:
            continue
        if position and position["pool"] == f["pool"]:
            continue
        if f["pool"] in echt_zustand.get("freigaben", {}):
            continue
        if jetzt - gefragt.get(f["pool"], 0) < rk["frage_pause_stunden"] * 3600:
            continue
        apr = f.get("apr") or 0
        if (f.get("apr_laeufe") or 99) < 3 or (f["apr_min_2h"] if f.get("apr_min_2h") is not None else 9999) < 500:
            continue  # unsicherer Messwert, nicht fragen
        if st.get("netto_min_prozent") and (f.get("netto_apr") is None or f["netto_apr"] < st["netto_min_prozent"]):
            continue  # nach Abzug des Kursrisikos nicht mehr attraktiv
        ok, art = paarfilter.erlaubt(f, dollar.get(f["chain"], set()), top or {}, st["max_kursabweichung_prozent"])
        if hand:
            lohnt, warum = handposition.lohnt(hand, apr, f["chain"], f.get("gebuehr_prozent"), hcfg, f.get("pool"))
            print("Umstieg", f["paar"], "lohnt" if lohnt else "lohnt nicht", warum)
            if not lohnt:
                continue
            f = {**f, "umstieg": warum}
        if apr >= rk["ausnahme_apr"]:
            grund = "außergewöhnlich hoch" + ("" if ok else f" (Paar außerhalb deiner Regel: {art})") + \
                (f", ich bin gerade in {position['paar']} – wechseln?" if position else "")
            fragen_liste.append((f, grund))
        elif ok and not position and rk["puffer_ab_apr"] <= apr < st["einstieg_apr"]:
            fragen_liste.append((f, f"knapp unter {st['einstieg_apr']} %, sonst alles erfüllt"))
    fragen_liste.sort(key=lambda x: -(x[0].get("apr") or 0))
    for f, grund in fragen_liste[:2]:
        apr = round(f.get("apr") or 0)
        apr_txt = f"{apr:,}".replace(",", ".")
        bereich = "" if f.get("art") == "tresor" else f" bei ±{f['bereich_prozent']} %"
        tresor = (f"\nBeefy-Tresor, Belohnung {f.get('belohnung')}, Kampagne bis {f['merkl']['ende']}"
                  if f.get("art") == "tresor" else "")
        netto_txt = f" (nach Kursrisiko ca. {round(f['netto_apr']):,} %)".replace(",", ".") if f.get("netto_apr") is not None else ""
        if hand:
            text = (f"🔄 <b>Umstieg lohnt sich</b>\n<b>{f['paar']}</b> ({f['chain']} · {f['dex']}): {apr_txt} % APR{netto_txt}"
                    f"{bereich}\n{f['umstieg']}\n" + (links.fuer_farm(f) or "") + tresor +
                    "\n\nDas Geld steckt in deiner Farm, umsteigen musst du selbst.")
            r = _api("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
            if r and r.get("ok"):
                gefragt[f["pool"]] = jetzt
            continue
        text = (f"❓ <b>Soll ich einsteigen?</b>\n<b>{f['paar']}</b> ({f['chain']} · {f['dex']}): {apr_txt} % APR{netto_txt}{bereich}"
                f"\n{grund}\n" + (links.fuer_farm(f) or "") + tresor +
                f"\n\nDeine Antwort holt der Bot beim nächsten Lauf ab (ca. {_naechster_lauf()} Uhr). "
                "Dann verschwinden die Knöpfe und du bekommst eine Bestätigung.")
        r = _api("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True,
                                 "reply_markup": {"inline_keyboard": [[
                                     {"text": "✅ Ja, einsteigen", "callback_data": f"ja|{f['pool']}"},
                                     {"text": "❌ Nein", "callback_data": f"nein|{f['pool']}"}]]}})
        if r and r.get("ok"):
            gefragt[f["pool"]] = jetzt
            offen_fragen[f["pool"]] = {"paar": f["paar"], "apr": apr, "stunden": rk["freigabe_stunden"],
                                       "bis": jetzt + rk["frage_gueltig_stunden"] * 3600}
