#!/usr/bin/env bash
# update.sh — 0.16.0 → pi-0.17.0 : UN INDEX IMPOSSIBLE N'EST PLUS ÉCRIT (#59, PR #68).
#
# ═══ CE QUE ÇA CHANGE ═════════════════════════════════════════════════════════════════════════
#
#   À une bascule de tarif en standard, l'émetteur peut reporter la valeur de l'ANCIEN registre
#   sous le numéro du NOUVEAU (#60) ; tout le lot en hérite. Mesuré : un registre à ~2 kWh écrit
#   à ~15,6 MWh — et toute « consommation de la période » rendait ~15 MWh. Le récepteur juge
#   désormais l'index d'un lot AVANT de l'écrire (`index_filtre.py`) :
#     - signature : à TOUTE bascule, la valeur de l'ancien registre est rejetée ;
#     - impossible : recul, ou hausse au-delà de 36 kVA (plafond jamais sous 300 s, mesuré sur
#       l'heure COMPTEUR quand elle existe) ;
#     - réancrage : 3 lots rejetés concordants entre eux font accepter la nouvelle valeur —
#       un registre ne reste jamais figé.
#   Rejeté, l'index n'est PAS écrit (vide, pas faux) ; la courbe du lot, juste, reste écrite.
#
# ═══ CE QUI EST TOUCHÉ, ET RIEN D'AUTRE ═══════════════════════════════════════════════════════
#
#   `ben-telemetry` SEULEMENT — le sink LoRa, qui n'existe QUE sur les boîtiers Radio. Sur un
#   Filaire l'unité est absente et c'est NORMAL : rien à redémarrer, l'update réussit quand
#   même (le lecteur filaire lit l'index dans la trame, sans le défaut #60). La façade radio
#   (`ben-radio`) n'est PAS redémarrée. ⚠️ Elle publie en QoS 0 : une trame reçue pendant les
#   quelques secondes du redémarrage de ben-telemetry est PERDUE (un lot de courbe au plus,
#   d'ordinaire) — l'index, cumulatif, se rattrape au lot suivant.
#   Aucune migration, aucun fichier hors du dépôt.
#
# ═══ CONTRÔLE D'EFFET ═════════════════════════════════════════════════════════════════════════
#
#   On ne peut PAS exiger un rejet : sur un boîtier sain, aucun index n'est impossible. On exige
#   donc ce qui doit être vrai partout : ben-telemetry ACTIF et STABLE (pas de boucle de
#   redémarrage sous Restart=always, qui masquerait un crash à l'import), et /health avec
#   db=true — JAMAIS /info, qui a brûlé pi-0.9.12.
#
# ═══ RETOUR ARRIÈRE ═══════════════════════════════════════════════════════════════════════════
#
#   L'ancien `ben_telemetry.py` ignore les clés `index_acceptes`, `dernier_registre` et
#   `index_candidats` de lora-state.json. Rien à restaurer.

set -euo pipefail
TR="→ pi-0.17.0"
log()  { echo "[update $TR] $*"; }
warn() { echo "[update $TR] ⚠ $*" >&2; }
fail() { echo "[update $TR] ✗ ERREUR : $*" >&2; exit 1; }
REPO="${REPO_PATH:-/opt/ben/repo}"
SRC="$REPO/src/pi"
API="http://127.0.0.1:8087/health"

# ═══ PRÉFLIGHT ① — les fichiers livrés sont là et se lisent ═══════════════════════════════════
for f in "$SRC/ben-telemetry/ben_telemetry.py" "$SRC/ben-telemetry/index_filtre.py" \
         "$SRC/ben-telemetry/test_index_filtre.py"; do
    [ -f "$f" ] || fail "absent du dépôt : $f (checkout pi-0.17.0 incomplet ?)"
done
# ⚠️ `ast.parse`, JAMAIS `py_compile` : celui-ci écrit dans __pycache__, qui appartient à root.
python3 - "$SRC/ben-telemetry" <<'PYEOF' || fail "un fichier de ben-telemetry ne compile pas"
import ast, pathlib, sys
for nom in ("ben_telemetry.py", "index_filtre.py"):
    p = pathlib.Path(sys.argv[1]) / nom
    ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
PYEOF
log "préflight ① OK (3 fichiers présents, syntaxe vérifiée)"

# ═══ PRÉFLIGHT ② — LE BANC LIVRÉ, SUR LE PYTHON DU BOÎTIER ════════════════════════════════════
# ⓘ Purement calculatoire et déterministe (aucun délai) : base SQLite jetable, `STATE_PATH`
#   détourné — ni l'état du boîtier ni ses mesures ne sont touchés. `TMPDIR=/var/tmp` : /tmp
#   peut être un tmpfs étroit sur un Pi Zero.
cd "$SRC/ben-telemetry"
TMPDIR=/var/tmp python3 test_index_filtre.py >/dev/null 2>&1 \
    || fail "le banc test_index_filtre.py échoue sur ce boîtier — NE PAS déployer"
cd "$REPO"
log "préflight ② OK (banc du filtre d'index vert, sur le Python du boîtier)"

# ═══ PRÉFLIGHT ③ — LE FILTRE EST BRANCHÉ, ET SES TROIS CORRECTIONS DE REVUE SONT LÀ ════════════
# Sur l'ARBRE SYNTAXIQUE, docstrings retirées : la prose de ces fichiers cite les clauses qu'on
# affirme, un grep passerait au vert sur un code qui ne les applique plus.
python3 - "$SRC/ben-telemetry/ben_telemetry.py" "$SRC/ben-telemetry/index_filtre.py" <<'PYEOF' \
    || fail "le filtre d'index n'est pas branché comme attendu"
import ast, pathlib, sys

def code_nu(chemin):
    arbre = ast.parse(pathlib.Path(chemin).read_text(encoding="utf-8"))
    for n in ast.walk(arbre):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if (n.body and isinstance(n.body[0], ast.Expr)
                    and isinstance(n.body[0].value, ast.Constant)
                    and isinstance(n.body[0].value.value, str)):
                n.body.pop(0)
    return ast.unparse(arbre)

bt, filtre = (code_nu(a) for a in sys.argv[1:3])
ko = []
if "index_filtre.decider(" not in bt:
    ko.append("le récepteur n'appelle pas le filtre avant d'écrire")
if "ts_juge = meter_ts_list[0] if" not in bt:
    ko.append("le plafond n'est pas mesuré sur l'heure compteur")
if "N_REANCRAGE" not in filtre:
    ko.append("pas de réancrage — un registre pourrait rester figé")
if "DT_MIN_S" not in filtre:
    ko.append("pas de plancher au plafond — une horloge revenue en arrière rejetterait tout")
if ko:
    print("\n".join("  " + k for k in ko), file=sys.stderr); sys.exit(1)
print("  filtre branché, heure compteur, réancrage, plancher")
PYEOF
log "préflight ③ OK (filtre vérifié sur l'arbre, docstrings retirées)"

# ═══ LA POSE ══════════════════════════════════════════════════════════════════════════════════
if systemctl cat ben-telemetry.service >/dev/null 2>&1; then
    sudo systemctl restart ben-telemetry
    # 🚨 Lu APRÈS le restart : un redémarrage manuel peut REMETTRE NRestarts à zéro. Lu avant,
    #    un boîtier sain dont le compteur valait 3 donnerait 3 → 0, donc un faux échec rejoué
    #    toutes les 10 min.
    AVANT=$(systemctl show -p NRestarts --value ben-telemetry)
    log "ben-telemetry redémarré"
    # ⭐ STABLE, pas seulement actif : sous Restart=always, un crash à l'import se lit
    #    « active » une seconde sur deux. On compte les redémarrages AUTOMATIQUES sur 60 s
    #    (l'import seul prend plusieurs secondes sur un Pi Zero).
    sleep 60
    systemctl is-active --quiet ben-telemetry || fail "ben-telemetry n'est pas actif après redémarrage"
    APRES=$(systemctl show -p NRestarts --value ben-telemetry)
    [ "$APRES" = "$AVANT" ] \
        || fail "ben-telemetry redémarre en boucle ($AVANT → $APRES en 60 s)"
    log "✓ ben-telemetry actif et stable depuis 60 s"
else
    log "ⓘ pas de ben-telemetry ici — boîtier FILAIRE, le filtre ne le concerne pas"
fi

# ═══ CONTRÔLE D'EFFET ═════════════════════════════════════════════════════════════════════════
# 🚨 Sur /health, JAMAIS /info — cette route n'existe pas, et l'avoir interrogée a BRÛLÉ
#    pi-0.9.12. /health prouve en plus que la base est lisible (db: true).
python3 - "$API" <<'PYEOF' || fail ":8087 ne sert pas — l'app du parc et Home Assistant en dépendent"
import json, sys, time, urllib.request
url, dernier = sys.argv[1], "aucune tentative"
for _ in range(12):           # 12 × 5 s = 60 s
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            d = json.load(r)
    except Exception as e:
        dernier = f"/health injoignable : {e}"; time.sleep(5); continue
    if not d.get("db"):
        print(f"  /health répond mais db=false : {d}", file=sys.stderr); sys.exit(1)
    print(f"  :8087 /health OK — db lisible")
    sys.exit(0)
print(f"  {dernier}", file=sys.stderr); sys.exit(1)
PYEOF
log "✓ :8087 sert, et la base est lisible"
log "✓ update OK"
