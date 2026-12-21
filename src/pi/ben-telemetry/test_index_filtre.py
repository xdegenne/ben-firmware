#!/usr/bin/env python3
"""Banc du filtre d'index AVANT écriture (#59).

🚨 LE DÉFAUT GARDÉ : à une bascule de tarif, un lot entier portait le numéro du
   NOUVEAU registre avec la valeur de l'ANCIEN — mesuré : ~2 kWh écrit ~15,6 MWh.
   Le garde historique passait APRÈS l'écriture et accusait le lot JUSTE suivant.

⚖️ Ce banc rejoue la bascule sur le VRAI `on_recv_curve`, avec une vraie base
   SQLite, et lit ce qui a été ÉCRIT — pas ce que le code dit avoir fait.

    python3 src/pi/ben-telemetry/test_index_filtre.py
"""
import logging
import pathlib
import sys
import tempfile
import types

R = pathlib.Path(__file__).resolve().parent.parent          # …/src/pi

sys.modules.setdefault("paho", types.ModuleType("paho"))
sys.modules.setdefault("paho.mqtt", types.ModuleType("paho.mqtt"))
_mqtt = types.ModuleType("paho.mqtt.client")
_mqtt.Client = object
sys.modules.setdefault("paho.mqtt.client", _mqtt)

sys.path[:0] = [str(R / "store"), str(R / "lora-receiver"), str(R / "ben-telemetry"),
                str(R / "publisher")]

import db                    # noqa: E402
import frame_codec as fc     # noqa: E402
import ben_telemetry as bt   # noqa: E402
import index_filtre as f     # noqa: E402

echecs = []


def verifie(nom, obtenu, attendu):
    if obtenu == attendu:
        print(f"  ✓ {nom}")
    else:
        print(f"  ✗ {nom}\n      attendu : {attendu!r}\n      obtenu  : {obtenu!r}")
        echecs.append(nom)


# ── 1. Les règles, sur le casier seul ─────────────────────────────────────────
print("── les règles ──────────────────────────────────────────────")
c = {"s1": [15_600_000, 1000.0], "s2": [2_000, 900.0]}
verifie("progression normale acceptée", f.juger(c, "s1", 15_600_050, 1060.0, "s1"), None)
verifie("recul rejeté", f.juger(c, "s1", 15_599_000, 1060.0, "s1") is not None, True)
verifie("36 kVA pile acceptés sur 10 min (10 Wh/s + 1)",
        f.juger(c, "s1", 15_606_001, 1600.0, "s1"), None)
verifie("au-delà de 36 kVA rejeté", f.juger(c, "s1", 15_606_002, 1600.0, "s1") is not None, True)
verifie("⚖️ LE CAS MESURÉ : s2 connu à 2 kWh reçu à 15,6 MWh",
        f.juger(c, "s2", 15_600_001, 1061.0, "s1") is not None, True)
c2 = {"s1": [15_600_000, 1000.0]}
verifie("⚖️ TEMPO ROUGE : registre jamais vu, valeur de l'ancien → rejeté",
        f.juger(c2, "s6", 15_600_001, 1001.0, "s1") is not None, True)
verifie("registre jamais vu, valeur à lui → accepté",
        f.juger(c2, "s6", 431_000, 1001.0, "s1"), None)
verifie("registre jamais vu, même registre que le lot précédent → pas de signature",
        f.juger(c2, "s6", 15_600_001, 1001.0, "s6"), None)
verifie("aucun historique du tout → accepté", f.juger({}, "s1", 42, 1.0, None), None)

print("── revue de #68 ────────────────────────────────────────────")
# a. La signature sur un registre CONNU : s3 (HC) vu il y a 16 h à 200 kWh, s4 (HP) à
#    400 kWh ; à la bascule, l'émetteur reporte la valeur HP sous le numéro HC (#60).
H = 3600.0
ca = {"s3": [200_000, 0.0], "s4": [400_000, 16 * H - 30]}
verifie("🚨 a. bascule vers un registre CONNU, valeur de l'ancien → rejetée",
        f.juger(ca, "s3", 400_005, 16 * H, "s4") is not None, True)
verifie("   contre-témoin : la même bascule avec SA valeur → acceptée",
        f.juger(ca, "s3", 200_300, 16 * H, "s4"), None)

# b. Le réancrage : s3 accepté trop haut (400 kWh), sa vraie valeur est 200 kWh.
cb, cand = {"s3": [400_000, 0.0]}, {}
r1 = f.decider(cb, cand, "s3", 200_000, 120.0, "s3")
r2 = f.decider(cb, cand, "s3", 200_010, 240.0, "s3")
r3 = f.decider(cb, cand, "s3", 200_020, 360.0, "s3")
verifie("🚨 b. 1er et 2e lots concordants encore rejetés", (r1[0] is not None, r2[0] is not None),
        (True, True))
verifie("   3e lot concordant : accepté et RÉANCRÉ", (r3[0], r3[1] is not None), (None, True))
verifie("   le casier porte la nouvelle valeur", cb["s3"][0], 200_020)
verifie("   le lot suivant passe sans bruit", f.decider(cb, cand, "s3", 200_030, 480.0, "s3"),
        (None, None))
cp, candp = {"s3": [200_000, 0.0]}, {}
f.decider(cp, candp, "s3", 9_000_000, 120.0, "s3")             # un poison isolé
f.decider(cp, candp, "s3", 200_010, 240.0, "s3")               # le juste revient
f.decider(cp, candp, "s3", 9_000_001, 360.0, "s3")
f.decider(cp, candp, "s3", 200_020, 480.0, "s3")
verifie("   contre-témoin : des poisons ISOLÉS ne réancrent jamais", cp["s3"][0], 200_020)
cs, cands = {"s3": [200_000, 0.0], "s4": [400_000, 100.0]}, {}
for k in range(5):
    f.decider(cs, cands, "s3", 400_001 + k, 120.0 + k, "s4")   # signature à chaque fois
verifie("   un rejet par SIGNATURE ne compte pas pour le réancrage", cs["s3"][0], 200_000)

# c. L'horloge.
cc = {"s1": [5_000, 1000.0]}
verifie("🚨 c. horloge revenue en ARRIÈRE (dt < 0) : jugée au plancher, pas à 1 Wh",
        f.juger(cc, "s1", 5_800, 900.0, "s1"), None)
verifie("   et un poison y reste rejeté — « tout accepter » l'aurait écrit",
        f.juger(cc, "s1", 15_600_000, 900.0, "s1") is not None, True)
cr, candr = {"s1": [5_000, 1000.0]}, {}
rr = [f.decider(cr, candr, "s1", v, t, "s1")[0] is None
      for v, t in [(9_000, 900.0), (9_010, 1020.0), (9_020, 1140.0)]]
verifie("   vrai saut de 4 kWh après coupure, horloge fausse : 2 lots perdus, puis réancré",
        rr, [False, False, True])
verifie("   mais un recul reste rejeté, quelle que soit l'horloge",
        f.juger(cc, "s1", 4_999, 900.0, "s1") is not None, True)
verifie("   lot retransmis : +100 Wh en 5 s accepté (plancher 300 s)",
        f.juger(cc, "s1", 5_100, 1005.0, "s1"), None)
verifie("   le poison de 15 MWh reste rejeté, même sur 5 s",
        f.juger(cc, "s1", 15_600_000, 1005.0, "s1") is not None, True)

# ── 2. Le vrai chemin, de la trame à la base ─────────────────────────────────
CLE = bytes(range(32))
PDL = 0
_seq = [0]


def lot(index_id, index_value, standard=True, heure_compteur=None):
    """`heure_compteur` : (aa, mm, jj, hh, mi, ss) en heure d'hiver → horodate valide."""
    _seq[0] += 1
    extra = {}
    if heure_compteur:
        extra = dict(ts_valid=True, ts=b"H" + bytes(heure_compteur))
    brut = fc.encode_curve(CLE, boot_count=1, msg_count=_seq[0], batch_seq=_seq[0],
                           index_id=index_id, index_value=index_value,
                           papp=[1500, 1520, 1540], period_ds=20, src_standard=standard,
                           **extra)
    return fc.decode(brut, CLE)


class Pieges(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lignes = []

    def emit(self, r):
        self.lignes.append(r.getMessage())


def ecrit(conn, recu):
    """(index_id, index_value, nb de points) du lot reçu à `recu`.
    ⓘ Les points d'un lot sont horodatés EN REMONTANT depuis la réception (2 s
      d'écart) : le lot occupe [recu − 10, recu], et les lots sont espacés de 30 s."""
    return [tuple(r) for r in conn.execute(
        "SELECT index_id, index_value, count(*) FROM measurements "
        "WHERE ts BETWEEN ? AND ? GROUP BY index_id, index_value", (recu - 10, recu))]


with tempfile.TemporaryDirectory() as rep:
    conn = db.connect(str(pathlib.Path(rep) / "m.db"))
    bt.measurements_db = conn
    bt.db = db
    bt.STATE_PATH = str(pathlib.Path(rep) / "state.json")
    bt.blink_rgb = lambda *a, **k: None
    bt.state.update(indexes={}, index_acceptes={}, dernier_registre=None, index_candidats={})
    pieges = Pieges()
    bt.log.addHandler(pieges)

    T = 1_792_000_000
    print("── ⚖️ la bascule du 2026, rejouée ──────────────────────────")
    bt.on_recv_curve(lot(2, 2_000), -60, 8.0, PDL, T, 2.0)           # s2 connu, ~2 kWh
    bt.on_recv_curve(lot(1, 15_600_000), -60, 8.0, PDL, T + 60, 2.0)  # bascule vers s1
    pieges.lignes.clear()
    bt.on_recv_curve(lot(2, 15_600_001), -60, 8.0, PDL, T + 90, 2.0)  # 🚨 empoisonné
    verifie("le lot empoisonné est écrit SANS index, courbe gardée (3 points)",
            ecrit(conn, T + 90), [(2, None, 3)])
    verifie("   et le rejet est journalisé une fois",
            sum("INDEX REJETÉ" in l for l in pieges.lignes), 1)
    pieges.lignes.clear()
    bt.on_recv_curve(lot(2, 2_010), -60, 8.0, PDL, T + 120, 2.0)      # le lot juste
    verifie("le lot JUSTE qui suit est écrit avec son index",
            ecrit(conn, T + 120), [(2, 2_010, 3)])
    verifie("⭐ et n'est PLUS accusé de décroissance",
            [l for l in pieges.lignes if "décroissance" in l or "REJETÉ" in l], [])

    print("── contre-témoins ──────────────────────────────────────────")
    bt.on_recv_curve(lot(2, 2_030), -60, 8.0, PDL, T + 180, 2.0)
    verifie("progression normale : index écrit", ecrit(conn, T + 180), [(2, 2_030, 3)])
    bt.on_recv_curve(lot(3, 431_000), -60, 8.0, PDL, T + 240, 2.0)
    verifie("registre neuf avec SA valeur : index écrit", ecrit(conn, T + 240), [(3, 431_000, 3)])
    bt.on_recv_curve(lot(4, 431_010), -60, 8.0, PDL, T + 300, 2.0)
    verifie("faux positif possible (valeurs voisines) : seul le 1er lot y perd",
            ecrit(conn, T + 300), [(4, None, 3)])
    bt.on_recv_curve(lot(4, 431_020), -60, 8.0, PDL, T + 360, 2.0)
    verifie("   le lot suivant du même registre est écrit", ecrit(conn, T + 360), [(4, 431_020, 3)])

    print("── revue de #68, sur le vrai chemin ───────────────────────")
    bt.state.update(indexes={}, index_acceptes={}, dernier_registre=None, index_candidats={})
    # c. Heure COMPTEUR : 10 min de compteur séparent les deux lots, mais le Pi ne voit
    #    que 60 s entre leurs réceptions (lot retenu puis relâché). +5 kWh tiennent sous
    #    36 kVA en 10 min (6 001 Wh), PAS sous le plancher de 300 s (3 001 Wh) : seule
    #    l'heure compteur les accepte — ⚖️ ce cas départage les deux horloges.
    bt.on_recv_curve(lot(5, 698_000, heure_compteur=(26, 12, 21, 18, 0, 0)), -60, 8.0, PDL,
                     T + 5000, 2.0)
    bt.on_recv_curve(lot(5, 703_000, heure_compteur=(26, 12, 21, 18, 10, 0)), -60, 8.0, PDL,
                     T + 5060, 2.0)
    verifie("🚨 c. l'heure COMPTEUR juge le bond, pas l'heure de réception du Pi",
            bt.state["index_acceptes"]["s5"][0], 703_000)
    # b. Réancrage de bout en bout : s5 est retenu à 703 kWh ; la vérité est 600 kWh.
    pieges.lignes.clear()
    for k, (v, mi) in enumerate([(600_000, 20), (600_010, 22), (600_020, 24), (600_030, 26)]):
        bt.on_recv_curve(lot(5, v, heure_compteur=(26, 12, 21, 18, mi, 0)), -60, 8.0, PDL,
                         T + 6000 + 120 * k, 2.0)
    verifie("🚨 b. réancré au 3e lot concordant, écrit ensuite",
            [ecrit(conn, T + 6000 + 120 * k)[0][1] for k in range(4)],
            [None, None, 600_020, 600_030])
    verifie("   réancrage journalisé UNE fois",
            sum("RÉANCRÉ" in l for l in pieges.lignes), 1)

    print("── historique : pas de double-écriture d'un index rejeté ───")
    bt.state.update(indexes={}, index_acceptes={}, dernier_registre=None)
    base_id = next(k for k, v in bt.INDEX_NAMES.items() if v == "BASE")
    bt.on_recv_curve(lot(base_id, 5_000_000, standard=False), -60, 8.0, PDL, T + 400, 2.0)
    bt.on_recv_curve(lot(base_id, 4_000_000, standard=False), -60, 8.0, PDL, T + 460, 2.0)
    verifie("colonne `base` vide sur le lot rejeté",
            [tuple(r) for r in conn.execute(
                "SELECT DISTINCT base, index_value FROM measurements WHERE ts BETWEEN ? AND ?",
                (T + 450, T + 460))], [(None, None)])

    print("── le casier vit PAR COMPTEUR ──────────────────────────────")
    bt.state.update(adco="000000000001")
    bt.on_recv_boot(fc.decode(fc.encode_boot(CLE, boot_count=2, msg_count=999,
                                             tlvs=[(fc.T_ADCO, b"000000000002")]), CLE),
                    -60, 8.0, PDL, 0x10)
    verifie("un nouvel ADCO vide le casier du filtre", bt.state["index_acceptes"], {})
    conn.close()

print()
if echecs:
    print(f"❌ {len(echecs)} cas en échec : " + ", ".join(echecs))
    sys.exit(1)
print("✅ tous les cas passent")
