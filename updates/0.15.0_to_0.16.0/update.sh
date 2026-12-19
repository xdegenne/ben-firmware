#!/usr/bin/env bash
# update.sh — 0.15.0 → pi-0.16.0 : L'API LOCALE PARLE `ref`, N'EMPILE PLUS LES COURBES,
#                                  ET LE BOÎTIER N'ANNONCE QUE SON IPv4.
#
# ═══ CE QUE ÇA CHANGE ═════════════════════════════════════════════════════════════════════════
#
#   ① #34 — `/pdls` expose la `ref` du compteur et toutes les routes acceptent `?ref=` :
#      l'app désigne un compteur comme au cloud. `pdl_index` reste accepté (apps publiées).
#   ② #63 — une seule route lourde CALCULE à la fois ; une requête remplacée par une plus
#      récente du même client répond 409 ; un client parti interrompt sa requête SQLite.
#      Mesuré : 5 courbes 2 j lancées comme une app 1.7.0 — 28 s avant, 9,6 s après,
#      /ping à 18 ms en pleine rafale.
#   ③ #62 — avahi ne publie plus l'AAAA : Android ne voyait pas un boîtier ayant une IPv6
#      (nsd_android ne transmet qu'UNE adresse, l'app ne garde que l'IPv4). Corrige aussi
#      les apps déjà publiées.
#
# ═══ CE QUI EST TOUCHÉ, ET RIEN D'AUTRE ═══════════════════════════════════════════════════════
#
#   `ben-local-api` (un seul processus, :8087 ET :8088) et `avahi-daemon`. Ni la base, ni le
#   lecteur TIC, ni la radio, ni le publisher : LA COLLECTE ET L'ENVOI AU CLOUD NE S'ARRÊTENT
#   PAS, quoi qu'il arrive ici. Aucune migration.
#
# ═══ 🚨 CE QUE LE PRÉFLIGHT NE FAIT PAS, EXPRÈS ═══════════════════════════════════════════════
#
#   `test_courbes_abandonnees.py` NE TOURNE PAS ICI. Ses délais sont réglés pour une machine
#   de développement : sur un Pi Zero chargé, deux de ses sept cas dépassent leurs délais SANS
#   AUCUN DÉFAUT (mesuré le 20/12 : un calcul de 3 M d'itérations y prend > 30 s), alors que
#   le vrai service tient /ping à 18 ms. Un préflight qui dépend du minutage d'un boîtier
#   occupé est un garde-fou faux — et un garde-fou faux brûle une version (pi-0.9.12). Ce
#   banc tourne en CI ; ici on vérifie la STRUCTURE du code livré, sur l'arbre syntaxique.
#
# ═══ AVAHI : PAS DE BOUCLE DE REJEU ═══════════════════════════════════════════════════════════
#
#   La conf d'origine est sauvegardée avant toute écriture. Si le démon refuse la nouvelle,
#   on REMET l'ancienne et on CONTINUE (⚠ dans le journal) au lieu d'échouer : un échec
#   laisserait `device.json` non bumpé, donc l'update rejouée à chaque tick, donc avahi ET
#   l'API locale redémarrés toutes les 10 min pour un défaut qui ne se corrigera pas seul —
#   exactement la panne de pi-0.9.12. Le boîtier reste alors annoncé comme avant.
#
# ═══ RETOUR ARRIÈRE ═══════════════════════════════════════════════════════════════════════════
#
#   Code : l'ancien `local_api.py` ignore `ref` et sert comme avant. Avahi : la conf d'origine
#   est dans /var/backups/ben/avahi-daemon.conf.avant-0.16.0 — la remettre et redémarrer.
#   Les deux clés posées ne gênent pas l'ancien firmware, qui ne lit pas cette conf.

set -euo pipefail
TR="→ pi-0.16.0"
log()  { echo "[update $TR] $*"; }
warn() { echo "[update $TR] ⚠ $*" >&2; }
fail() { echo "[update $TR] ✗ ERREUR : $*" >&2; exit 1; }
REPO="${REPO_PATH:-/opt/ben/repo}"
SRC="$REPO/src/pi"
AVAHI_CONF=/etc/avahi/avahi-daemon.conf
AVAHI_SAUVE=/var/backups/ben/avahi-daemon.conf.avant-0.16.0
IPV4_SEUL="$REPO/config/avahi/ipv4-seul.sh"

# ═══ PRÉFLIGHT ⓞ — le droit d'écrire hors du dépôt ════════════════════════════════════════════
sudo -n true 2>/dev/null \
    || fail "l'agent (ben) n'a pas de sudo sans mot de passe — /etc/sudoers.d/ben-firmware manque"
log "préflight ⓞ OK (sudo sans mot de passe pour $(id -un))"

# ═══ PRÉFLIGHT ① — les fichiers livrés sont là et se lisent ═══════════════════════════════════
for f in "$SRC/store/local_api.py" "$SRC/store/test_ref_compteur.py" "$IPV4_SEUL"; do
    [ -f "$f" ] || fail "absent du dépôt : $f (checkout pi-0.16.0 incomplet ?)"
done
[ -x "$IPV4_SEUL" ] || fail "$IPV4_SEUL n'est pas exécutable"
bash -n "$IPV4_SEUL" || fail "$IPV4_SEUL : erreur de syntaxe"
# ⚠️ `ast.parse`, JAMAIS `py_compile` : celui-ci écrit dans __pycache__, qui appartient à root.
python3 - "$SRC/store/local_api.py" <<'PYEOF' || fail 'local_api.py ne compile pas'
import ast, pathlib, sys
p = pathlib.Path(sys.argv[1]); ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
PYEOF
log "préflight ① OK (3 fichiers présents, syntaxe vérifiée)"

# ═══ PRÉFLIGHT ② — le banc déterministe, sur le Python du boîtier ═════════════════════════════
# ⓘ `TMPDIR=/var/tmp` : /tmp peut être un tmpfs étroit. Le banc travaille sur une base jetable.
cd "$SRC/store"
TMPDIR=/var/tmp python3 test_ref_compteur.py >/dev/null 2>&1 \
    || fail "le banc test_ref_compteur.py échoue sur ce boîtier — NE PAS déployer"
cd "$REPO"
log "préflight ② OK (banc de la ref du compteur vert)"

# ═══ PRÉFLIGHT ③ — LES TROIS RÈGLES DE #63 SONT DANS LE CODE ══════════════════════════════════
# Sur l'ARBRE SYNTAXIQUE, docstrings retirées : la prose de ce fichier cite les clauses qu'on
# affirme, un grep passerait au vert sur un code qui ne les applique plus.
python3 - "$SRC/store/local_api.py" <<'PYEOF' || fail "une règle de #63 manque dans le code livré"
import ast, pathlib, sys
arbre = ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
for n in ast.walk(arbre):
    if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        if (n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
                and isinstance(n.body[0].value.value, str)):
            n.body.pop(0)
code = ast.unparse(arbre)
ko = []
if "_CALCUL.acquire(" not in code:
    ko.append("les routes lourdes ne sont plus sérialisées")
if "set_progress_handler(" not in code:
    ko.append("un client parti n'interrompt plus sa requête SQLite")
if "self._differer = True" not in code:
    ko.append("la réponse est écrite SOUS le verrou — un client muet bloquerait tout le monde")
if ko:
    print("\n".join("  " + k for k in ko), file=sys.stderr); sys.exit(1)
print("  les 3 règles sont dans le code")
PYEOF
log "préflight ③ OK (règles de #63 vérifiées sur l'arbre)"

# ═══ PRÉFLIGHT ④ — LE SCRIPT AVAHI SUR UNE COPIE DE LA VRAIE CONF ═════════════════════════════
# 🚨 Une clé sous le mauvais groupe est FATALE pour avahi (vérifié sur avahi-daemon 0.8). On
#    l'éprouve donc d'abord sur une COPIE : chaque clé sous SON groupe, et un second passage
#    qui ne change plus rien.
COPIE=$(mktemp /var/tmp/avahi-preflight.XXXXXX)
trap 'rm -f "$COPIE"' EXIT
cp "$AVAHI_CONF" "$COPIE"
"$IPV4_SEUL" "$COPIE" >/dev/null || fail "ipv4-seul.sh échoue sur une copie de la conf"
[ "$("$IPV4_SEUL" "$COPIE")" = "inchangé" ] || fail "ipv4-seul.sh n'est pas idempotent sur cette conf"
python3 - "$COPIE" <<'PYEOF' || fail "ipv4-seul.sh poserait une clé hors de son groupe"
import sys
groupe, vu = None, {}
for ligne in open(sys.argv[1], encoding="utf-8"):
    l = ligne.strip()
    if l.startswith("[") and l.endswith("]"):
        groupe = l[1:-1]
    elif "=" in l and not l.startswith(("#", ";")):
        vu[l.split("=", 1)[0].strip()] = (groupe, l.split("=", 1)[1].strip())
attendu = {"use-ipv6": ("server", "no"), "publish-aaaa-on-ipv4": ("publish", "no")}
ko = [f"{k} = {vu.get(k)} au lieu de {v}" for k, v in attendu.items() if vu.get(k) != v]
if ko:
    print("  " + "\n  ".join(ko), file=sys.stderr); sys.exit(1)
PYEOF
log "préflight ④ OK (conf avahi éprouvée sur copie : clés dans leurs groupes, idempotent)"

# ═══ LA POSE ① — AVAHI ════════════════════════════════════════════════════════════════════════
# La sauvegarde n'est prise qu'UNE fois : un rejeu ne doit pas écraser l'original par la
# version déjà modifiée.
[ -f "$AVAHI_SAUVE" ] || sudo install -D -m 644 "$AVAHI_CONF" "$AVAHI_SAUVE"
# ⚠️ Le résultat est capturé À PART : dans un `[ "$(…)" = … ]`, un échec du script passerait
#    sous `set -e` et se lirait « inchangé ». Rien n'a encore été redémarré à ce point.
EFFET=$(sudo "$IPV4_SEUL" "$AVAHI_CONF") || fail "ipv4-seul.sh échoue sur la vraie conf"
if [ "$EFFET" = "changé" ]; then
    sudo systemctl restart avahi-daemon || true
    actif=no
    for _ in 1 2 3 4 5 6; do
        systemctl is-active --quiet avahi-daemon && { actif=yes; break; }
        sleep 2
    done
    if [ "$actif" = yes ]; then
        log "avahi : IPv4 seule, démon redémarré et actif"
    else
        warn "avahi REFUSE la nouvelle conf — l'originale est remise, le boîtier reste annoncé comme avant"
        sudo install -m 644 "$AVAHI_SAUVE" "$AVAHI_CONF"
        sudo systemctl restart avahi-daemon || warn "avahi ne redémarre pas non plus sur l'originale"
    fi
else
    log "avahi : déjà en IPv4 seule, rien à faire"
fi

# ═══ LA POSE ② — L'API LOCALE ═════════════════════════════════════════════════════════════════
sudo systemctl restart ben-local-api
log "ben-local-api redémarrée (:8087 et :8088)"

# ═══ CONTRÔLE D'EFFET ═════════════════════════════════════════════════════════════════════════
#
# 🚨 Sur /health, JAMAIS /info — cette route n'existe pas, et l'avoir interrogée a BRÛLÉ
#    pi-0.9.12. /health prouve en plus que la base est lisible (db: true).
# ⭐ Et `/pdls` doit porter la clé `ref` : c'est la preuve que le NOUVEAU code sert, et pas
#    un ancien processus resté debout. La clé est présente même quand la ref n'est pas
#    encore déclarée (valeur null) — on exige la CLÉ, jamais la valeur.
python3 <<'PYEOF' || fail ":8087 ne sert pas le code livré — l'app du parc et Home Assistant en dépendent"
import json, sys, time, urllib.request

def lire(route):
    with urllib.request.urlopen(f"http://127.0.0.1:8087{route}", timeout=10) as r:
        return json.load(r)

dernier = "aucune tentative"
for _ in range(12):           # 12 × 5 s = 60 s
    try:
        sante = lire("/health")
        pdls = lire("/pdls")
    except Exception as e:
        dernier = f"injoignable : {e}"; time.sleep(5); continue
    if not sante.get("db"):
        print(f"  /health répond mais db=false : {sante}", file=sys.stderr); sys.exit(1)
    sans_ref = [p.get("pdl_index") for p in pdls if "ref" not in p]
    if sans_ref:
        print(f"  /pdls sans clé `ref` (pdl {sans_ref}) : l'ancien code sert encore", file=sys.stderr)
        sys.exit(1)
    print(f"  :8087 OK — db lisible, {len(pdls)} compteur(s), `ref` exposée")
    sys.exit(0)
print(f"  {dernier}", file=sys.stderr); sys.exit(1)
PYEOF
log "✓ :8087 sert le code livré, et la base est lisible"

# ⓘ :8088 est RAPPORTÉ, pas exigé — même règle que pi-0.13.0 : un certificat sans SAN, que le
#   cloud ne peut pas lire, brûlerait la version sur un boîtier sain.
if curl -sk -o /dev/null --max-time 10 https://127.0.0.1:8088/ping; then
    log "ⓘ :8088 répond"
else
    warn ":8088 ne répond pas (non bloquant)"
fi
log "ⓘ avahi : $(systemctl is-active avahi-daemon) — $(grep -E '^(use-ipv6|publish-aaaa-on-ipv4)=' "$AVAHI_CONF" | tr '\n' ' ')"

log "✓ update OK"
