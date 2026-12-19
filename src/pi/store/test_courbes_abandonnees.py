#!/usr/bin/env python3
"""Banc des routes lourdes de l'API locale (#63) : une à la fois, et jamais
pour personne.

Il passe par un VRAI serveur HTTP sur la boucle locale et une VRAIE requête
SQLite longue (un CTE récursif) : ce qui est gardé, c'est l'interruption d'un
calcul en cours, qu'aucun appel direct de méthode ne montrerait.

  · un client qui RACCROCHE arrête son calcul (progress handler) ;
  · une requête REMPLACÉE par une plus récente du même client, même route,
    répond 409 au lieu de calculer jusqu'au bout ;
  · deux routes lourdes ne calculent JAMAIS en même temps ;
  · /chart ne remplace pas /consumption (clé = adresse ET route) ;
  · /ping reste vif pendant un calcul lourd.

    python3 src/pi/store/test_courbes_abandonnees.py
"""
import http.client
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import db  # noqa: E402
import local_api  # noqa: E402

CAS = []


def cas(fn):
    CAS.append(fn)
    return fn


# Un calcul SQLite de durée réglable : n itérations d'un CTE récursif.
_LENT = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<?) "
         "SELECT count(*) FROM c")

SUIVI = {"en_cours": 0, "max_simultanes": 0, "fins": [], "verrou": threading.Lock()}


class Banc(local_api.Handler):
    """Les quatre routes lourdes remplacées par un calcul de durée connue —
    seule la plomberie de `_lourde` est éprouvée, pas l'agrégation."""

    def log_message(self, *a):
        pass

    def _calcul(self, qs, nom):
        n = int(qs.get("n", ["1000"])[0])
        taille = int(qs.get("taille", ["0"])[0])
        with SUIVI["verrou"]:
            SUIVI["en_cours"] += 1
            SUIVI["max_simultanes"] = max(SUIVI["max_simultanes"], SUIVI["en_cours"])
        try:
            with self._connexion_surveillee() as conn:
                v = conn.execute(_LENT, (n,)).fetchone()[0]
            self._send({"route": nom, "n": v, "lest": "x" * taille})
        finally:
            with SUIVI["verrou"]:
                SUIVI["en_cours"] -= 1

    def _curve(self, qs):
        return self._calcul(qs, "curve")

    def _consumption(self, qs):
        return self._calcul(qs, "consumption")

    def _lourde(self, path, qs, faire):
        debut = time.monotonic()
        try:
            return super()._lourde(path, qs, faire)
        finally:
            with SUIVI["verrou"]:
                SUIVI["fins"].append((path, time.monotonic() - debut))


def serveur():
    chemin = str(pathlib.Path(tempfile.mkdtemp()) / "m.db")
    with db.connect(chemin) as c:
        c.commit()
    vrai = db.connect
    db.connect = lambda path=chemin, **kw: vrai(chemin, **kw)
    srv = local_api.ThreadingHTTPServer(("127.0.0.1", 0), Banc)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    for k in ("en_cours", "max_simultanes"):
        SUIVI[k] = 0
    SUIVI["fins"].clear()
    return srv, vrai


def arreter(srv, vrai):
    srv.shutdown()
    srv.server_close()
    db.connect = vrai


def get(port, chemin, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    c.request("GET", chemin)
    r = c.getresponse()
    corps = r.read()
    c.close()
    return r.status, json.loads(corps or b"{}")


def en_fond(port, chemin):
    res = {}

    def f():
        try:
            res["rep"] = get(port, chemin)
        except Exception as e:  # noqa: BLE001
            res["err"] = e
    t = threading.Thread(target=f, daemon=True)
    t.start()
    return t, res


def attendre(pred, delai=10.0):
    fin = time.monotonic() + delai
    while time.monotonic() < fin:
        if pred():
            return True
        time.sleep(0.02)
    return False


LONG = 400_000_000   # plusieurs dizaines de secondes s'il n'est pas interrompu


@cas
def un_client_qui_raccroche_arrete_son_calcul():
    srv, vrai = serveur()
    try:
        port = srv.server_address[1]
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(f"GET /curve?pdl_index=0&n={LONG} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        assert attendre(lambda: SUIVI["en_cours"] == 1), "le calcul n'a pas démarré"
        t0 = time.monotonic()
        s.close()                                     # l'app annule
        assert attendre(lambda: SUIVI["en_cours"] == 0, 5), \
            "le calcul a continué après le départ du client"
        assert time.monotonic() - t0 < 3
    finally:
        arreter(srv, vrai)


@cas
def une_requete_remplacee_repond_409_et_s_arrete():
    srv, vrai = serveur()
    try:
        port = srv.server_address[1]
        t1, r1 = en_fond(port, f"/curve?pdl_index=0&n={LONG}")
        assert attendre(lambda: SUIVI["en_cours"] == 1)
        statut, corps = get(port, "/curve?pdl_index=0&n=1000")   # le geste suivant
        assert statut == 200 and corps["n"] == 1000, (statut, corps)
        t1.join(5)
        assert not t1.is_alive(), "la requête remplacée a calculé jusqu'au bout"
        assert r1["rep"][0] == 409 and r1["rep"][1]["error"] == "superseded", r1
    finally:
        arreter(srv, vrai)


@cas
def deux_routes_lourdes_ne_calculent_jamais_ensemble():
    srv, vrai = serveur()
    try:
        port = srv.server_address[1]
        t1, r1 = en_fond(port, "/curve?pdl_index=0&n=3000000")
        assert attendre(lambda: SUIVI["en_cours"] == 1)
        t2, r2 = en_fond(port, "/consumption?pdl_index=0&n=3000000")
        t1.join(60)
        t2.join(60)
        # /consumption ne REMPLACE pas /curve : les deux aboutissent, l'une après l'autre.
        assert r1["rep"][0] == 200 and r2["rep"][0] == 200, (r1, r2)
        assert SUIVI["max_simultanes"] == 1, SUIVI["max_simultanes"]
    finally:
        arreter(srv, vrai)


@cas
def ping_reste_vif_pendant_un_calcul_lourd():
    srv, vrai = serveur()
    try:
        port = srv.server_address[1]
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(f"GET /curve?pdl_index=0&n={LONG} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        assert attendre(lambda: SUIVI["en_cours"] == 1)
        t0 = time.monotonic()
        assert get(port, "/ping")[0] == 200
        assert time.monotonic() - t0 < 1.0, "/ping a attendu le calcul lourd"
        s.close()
        assert attendre(lambda: SUIVI["en_cours"] == 0, 5)
    finally:
        arreter(srv, vrai)


@cas
def un_client_qui_ne_lit_plus_ne_bloque_pas_les_autres():
    """Revue de #65 : le verrou couvrait l'ÉCRITURE de la réponse. Un client
    qui cesse de lire une grosse réponse (téléphone sorti du WiFi) tenait le
    verrou, et toutes les routes lourdes de tous les clients attendaient."""
    srv, vrai = serveur()
    try:
        port = srv.server_address[1]
        muet = socket.create_connection(("127.0.0.1", port))
        muet.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        # Bien plus que les tampons d'envoi et de réception réunis. 64 Mo par
        # défaut ; `BANC_LEST_OCTETS` le réduit sur un Pi Zero (512 Mo de RAM,
        # tampons de quelques centaines de Ko), où l'update lance ce banc.
        lest = int(os.environ.get("BANC_LEST_OCTETS", 64 << 20))
        muet.sendall(f"GET /curve?pdl_index=0&n=10&taille={lest} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        time.sleep(1.5)                       # le serveur est coincé dans l'écriture
        t0 = time.monotonic()
        statut, corps = get(port, "/consumption?pdl_index=0&n=1000", timeout=10)
        assert statut == 200 and corps["n"] == 1000, (statut, corps)
        assert time.monotonic() - t0 < 3, "la route lourde a attendu un client muet"
        muet.close()
    finally:
        arreter(srv, vrai)


@cas
def deux_compteurs_ne_se_remplacent_pas():
    """Revue de #65 : la clé ignorait le compteur — /measurements du pdl 0 et
    du pdl 1, demandés ensemble par Home Assistant, se « remplaçaient »."""
    srv, vrai = serveur()
    try:
        port = srv.server_address[1]
        t1, r1 = en_fond(port, "/curve?pdl_index=0&n=3000000")
        assert attendre(lambda: SUIVI["en_cours"] == 1)
        statut, _ = get(port, "/curve?pdl_index=1&n=1000")
        t1.join(60)
        assert statut == 200 and r1["rep"][0] == 200, (statut, r1)
    finally:
        arreter(srv, vrai)


@cas
def client_parti_en_clair():
    a, b = socket.socketpair()
    try:
        assert local_api._client_parti(a) is False, "socket ouverte et muette"
        b.sendall(b"x")
        assert local_api._client_parti(a) is False, "des données ne sont pas une fermeture"
        a.recv(1)
        b.close()
        assert local_api._client_parti(a) is True, "le pair a fermé"
    finally:
        a.close()
    assert local_api._client_parti(a) is True, "socket fermée de notre côté"


if __name__ == "__main__":
    ko = 0
    for fn in CAS:
        try:
            t = time.monotonic()
            fn()
            print(f"✅ {fn.__name__} ({time.monotonic() - t:.1f} s)")
        except Exception as e:  # noqa: BLE001 — un délai dépassé est un échec, pas un plantage du banc
            ko += 1
            print(f"❌ {fn.__name__} : {type(e).__name__} {e}")
    print(f"{len(CAS) - ko}/{len(CAS)}")
    sys.exit(1 if ko else 0)
