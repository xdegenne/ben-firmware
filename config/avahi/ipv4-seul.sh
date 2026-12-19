#!/usr/bin/env bash
# Le boîtier n'annonce que son IPv4 en mDNS (ben-firmware#62).
#
# Pourquoi : avahi publie l'enregistrement AAAA (IPv6 globale) en plus du A.
# Le plugin Android de l'app (`nsd_android`) ne transmet qu'UNE adresse — en
# pratique l'IPv6 — et l'app ne retient que l'IPv4 : un boîtier déjà en ligne
# devenait INVISIBLE à l'écran de recherche, sans erreur. Prouvé le 19/12 sur
# un boîtier de test : ces deux réglages, et il apparaît aussitôt.
#
# Corriger ici répare AUSSI les versions de l'app déjà publiées.
# Rien d'autre n'utilise l'IPv6 du boîtier sur le LAN : l'API locale, le
# déballage et l'appairage passent par l'IPv4.
#
# Idempotent. Usage : ipv4-seul.sh [chemin du avahi-daemon.conf]
# Sortie : 0 et « change » / « inchangé » sur stdout ; ≠ 0 si le fichier manque.
set -euo pipefail

CONF="${1:-/etc/avahi/avahi-daemon.conf}"
[ -f "$CONF" ] || { echo "absent : $CONF" >&2; exit 1; }

avant=$(sha256sum "$CONF")

# Une clé peut être commentée (#use-ipv6=yes), active, ou absente.
# 🚨 Absente, elle s'ajoute sous SON groupe : `use-ipv6` sous [server],
#    `publish-aaaa-on-ipv4` sous [publish]. Une clé dans le mauvais groupe est
#    FATALE — « Invalid configuration key … in group "server" », le démon ne
#    démarre plus, et le boîtier disparaît du mDNS sur Android ET iOS : l'inverse
#    du but (revue de #64, vérifié sur avahi-daemon 0.8). Groupe absent : créé.
poser() {
  local cle="$1" valeur="$2" groupe="$3"
  if grep -qE "^[#[:space:]]*${cle}[[:space:]]*=" "$CONF"; then
    sed -i -E "s/^[#[:space:]]*${cle}[[:space:]]*=.*/${cle}=${valeur}/" "$CONF"
  elif grep -qE "^\[${groupe}\]" "$CONF"; then
    sed -i -E "/^\[${groupe}\]/a ${cle}=${valeur}" "$CONF"
  else
    printf '\n[%s]\n%s=%s\n' "$groupe" "$cle" "$valeur" >> "$CONF"
  fi
}
poser use-ipv6 no server
poser publish-aaaa-on-ipv4 no publish

if [ "$(sha256sum "$CONF")" = "$avant" ]; then echo "inchangé"; else echo "changé"; fi
