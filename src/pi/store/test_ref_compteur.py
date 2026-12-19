#!/usr/bin/env python3
"""Banc de la désignation d'un compteur par sa `ref` sur l'API locale (#34).

La `ref` est le seul terme commun entre l'app, le boîtier et le cloud. Ce banc
garde trois décisions :

  · `?ref=` désigne le compteur qui la porte, pas le compteur 0 ;
  · une `ref` INCONNUE rend 404 — jamais les mesures d'un autre compteur : c'est
    le cas d'une app dont la `ref` s'est périmée (compteur remplacé) ;
  · `?pdl_index=` reste accepté : les apps déjà publiées n'envoient que lui.

    python3 src/pi/store/test_ref_compteur.py
"""
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import db  # noqa: E402
import local_api  # noqa: E402

CAS = []


def cas(fn):
    CAS.append(fn)
    return fn


def base_a_deux_compteurs():
    """pdl 0 déclaré (ref-A), pdl 1 déclaré (ref-B), pdl 2 pas encore déclaré."""
    chemin = str(pathlib.Path(tempfile.mkdtemp()) / "m.db")
    with db.connect(chemin) as c:
        for i, adco, ref in ((0, "A0", "ref-A"), (1, "B1", "ref-B"), (2, "C2", None)):
            c.execute("INSERT INTO pdl (pdl_index, adco, first_seen, last_seen, ref) "
                      "VALUES (?, ?, 0, 0, ?)", (i, adco, ref))
        c.commit()
    vrai = db.connect
    db.connect = lambda path=chemin, **kw: vrai(chemin, **kw)
    return vrai


def qs(**kw):
    return {k: [str(v)] for k, v in kw.items()}


@cas
def la_ref_designe_son_compteur_et_pas_le_zero():
    vrai = base_a_deux_compteurs()
    try:
        assert local_api._pdl_demande(qs(ref="ref-B")) == (1, None)
        assert local_api._pdl_demande(qs(ref="ref-A"), defaut=0) == (0, None)
    finally:
        db.connect = vrai


@cas
def une_ref_inconnue_est_refusee_meme_avec_un_defaut():
    vrai = base_a_deux_compteurs()
    try:
        # 🚨 le défaut 0 de /live ne doit PAS rattraper une ref périmée
        pdl, refus = local_api._pdl_demande(qs(ref="ref-perimee"), defaut=0)
        assert pdl is None and refus == ({"error": "unknown_linky"}, 404), (pdl, refus)
    finally:
        db.connect = vrai


@cas
def pdl_index_reste_accepte_pour_les_apps_publiees():
    vrai = base_a_deux_compteurs()
    try:
        assert local_api._pdl_demande(qs(pdl_index=1)) == (1, None)
        assert local_api._pdl_demande({}, defaut=0) == (0, None)
        pdl, refus = local_api._pdl_demande({})
        assert refus == ({"error": "pdl_index_required"}, 400)
    finally:
        db.connect = vrai


@cas
def une_base_verrouillee_n_est_pas_une_ref_inconnue():
    """Revue de #61 : `database is locked` changé en 404 dirait à l'app que sa
    `ref` est périmée. L'erreur doit REMONTER — `do_GET` en fait un 503."""
    import sqlite3

    class _Verrou:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            raise sqlite3.OperationalError("database is locked")

    vrai = db.connect
    db.connect = lambda *a, **kw: _Verrou()
    try:
        try:
            r = local_api._pdl_demande(qs(ref="ref-A"))
        except sqlite3.OperationalError:
            return
        raise AssertionError(f"base verrouillée rendue comme {r!r}")
    finally:
        db.connect = vrai


@cas
def une_base_sans_colonne_ref_rend_une_ref_inconnue():
    import sqlite3

    class _Ancienne:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            raise sqlite3.OperationalError("no such column: ref")

    vrai = db.connect
    db.connect = lambda *a, **kw: _Ancienne()
    try:
        assert local_api._pdl_demande(qs(ref="ref-A")) == (None, ({"error": "unknown_linky"}, 404))
    finally:
        db.connect = vrai


@cas
def pdls_rend_la_ref_et_null_avant_declaration():
    vrai = base_a_deux_compteurs()
    try:
        with db.connect() as c:
            refs = db.known_refs(c)
        assert refs == {0: "ref-A", 1: "ref-B"}
        # /pdls fait `refs.get(pdl)` : un compteur non déclaré sort à null
        assert refs.get(2) is None
    finally:
        db.connect = vrai


if __name__ == "__main__":
    ko = 0
    for f in CAS:
        try:
            f()
            print(f"✅ {f.__name__}")
        except Exception as e:  # noqa: BLE001
            ko += 1
            print(f"❌ {f.__name__}: {e!r}")
    sys.exit(1 if ko else 0)
