"""Filtre d'index AVANT écriture (ben-firmware#59).

🚨 LE DÉFAUT : à un changement de tarif en standard, l'émetteur peut reporter la
   valeur de l'ANCIEN registre sous le numéro du NOUVEAU (#60 — `lastStdIndex`
   ignore à quel registre il appartient). Comme l'index n'est transmis qu'au
   keyframe, tout le lot en hérite : mesuré, un registre à ~2 kWh écrit à
   ~15,6 MWh sur 39 points, puis le lot suivant revient juste. Tout calcul
   « index de fin − index de début » sur la période rend alors ~15 MWh.

   Le garde historique de `ben_telemetry` (« registre en décroissance ») ne
   pouvait rien : il passe APRÈS l'écriture, ne voit que les RECULS — or le lot
   empoisonné est un BOND — et accusait donc le lot SUIVANT, qui est juste.

⭐ CE QUE FAIT CE FILTRE : il juge la valeur d'index d'un lot AVANT qu'elle soit
   écrite. Rejetée, elle n'est PAS écrite (vide, pas faux) ; la courbe de
   puissance du lot, elle, est juste et reste écrite. Deux motifs :

   1. IMPOSSIBLE POUR SON REGISTRE — recul, ou hausse supérieure à ce que
      36 kVA (le plus gros abonnement résidentiel) peut consommer depuis la
      dernière valeur ACCEPTÉE de ce registre. Même règle que le cloud
      (ben-api#43). 36 kVA = 10 Wh par seconde.
   2. SIGNATURE DU DÉFAUT — un registre vu pour la PREMIÈRE fois (sans
      historique, la règle 1 ne peut rien en dire) dont la valeur prolonge
      celle du registre précédent. C'est le cas d'un registre Tempo rouge resté
      muet des mois : 36 kVA × 9 mois couvrent n'importe quelle valeur, et seule
      la signature le trahit.

🚨 REVUE DE #68 — trois défauts de la première version, corrigés ici :

   a. LA SIGNATURE NE JOUAIT QUE POUR UN REGISTRE JAMAIS VU. Sur un registre
      connu, la règle 1 répondait seule, avec un plafond mesuré depuis la
      DERNIÈRE VUE de ce registre — 576 kWh après 16 h. Une bascule HP→HC où
      l'émetteur reporte la valeur HP (#60) passait dès que les deux registres
      étaient à moins de ça l'un de l'autre. ⇒ la signature juge TOUTE bascule,
      AVANT la règle 1.
   b. UN REGISTRE FIGÉ SANS ISSUE. Une valeur trop haute acceptée rendait toute
      valeur juste ultérieure « en recul », pendant des semaines, avec un
      WARNING par lot. ⇒ RÉANCRAGE : N lots rejetés consécutifs qui
      s'accordent ENTRE EUX (progression plausible de l'un à l'autre) font
      accepter la nouvelle valeur, journalisé une fois. Le lot empoisonné de
      #60 est isolé — un seul lot — et ne réancre jamais.
   c. L'HORLOGE. Le plafond se mesurait sur l'heure de RÉCEPTION du Pi (sans RTC).
      Une horloge revenue en arrière après une coupure donnait dt ≤ 0 → plafond
      de 1 Wh → index justes rejetés des heures ; un lot retransmis suivi du
      suivant donnait dt ≈ 5 s pour 2 min de consommation. ⇒ l'appelant passe
      l'heure COMPTEUR quand elle existe, et le plafond ne descend jamais sous
      DT_MIN_S — assez pour une retransmission, très loin des MWh d'un poison.
      ⚖️ Une durée NÉGATIVE (horloge revenue en arrière) prend aussi le plancher,
      plutôt que « tout accepter » : un vrai saut après coupure est rejeté deux
      lots puis RÉANCRÉ (b), alors qu'un poison arrivé pendant que l'horloge
      ment serait ÉCRIT. Perdre deux lots vaut mieux qu'écrire un faux index.

ⓘ Un vrai changement de niveau sur un même compteur n'existe pas : un compteur
  remplacé a un NOUVEL ADCO, et la trame de boot qui le porte remet ce casier à
  zéro (`on_recv_boot`). Le casier vit donc par compteur, sans dépendre du
  désappairage (#55).

Fonctions PURES sur un casier `{registre: [valeur, ts]}` : aucune E/S, testables
sans radio ni base.
"""

WH_PAR_SECONDE_MAX = 10      # 36 kVA = 36 000 W = 10 Wh/s
MARGE_WH = 1                 # la règle du cloud : +1 Wh d'arrondi
DT_MIN_S = 300               # plancher du plafond de bond : 3 001 Wh (revue c)
N_REANCRAGE = 3              # lots rejetés concordants pour réancrer (revue b)

SIGNATURE = "signature"
IMPOSSIBLE = "impossible"


def plafond(dt: float) -> float:
    """Ce qu'un compteur peut consommer en `dt` secondes, au plus."""
    return WH_PAR_SECONDE_MAX * max(0.0, dt) + MARGE_WH


def _juger(casier: dict, registre: str, valeur: int, ts: float,
           registre_precedent: str | None) -> tuple[str, str] | None:
    """(genre, motif) du rejet, ou None.

    `registre_precedent` : le registre du dernier lot REÇU, accepté ou non.
    🚨 Pas du dernier ACCEPTÉ : la signature ne doit juger que le PREMIER lot
    après une bascule. Avec le dernier accepté, un faux positif (deux registres
    de valeurs voisines) se répéterait à CHAQUE lot tant que le tarif ne change
    pas. Avec le dernier reçu, le lot suivant est sur le même registre et il est
    jugé sur ses propres mérites. Le lot empoisonné, lui, est toujours le premier
    après la bascule : il reste attrapé."""
    # 1. SIGNATURE — toute bascule, registre connu ou non (revue a). `tp` date du
    #    lot précédent : quelques dizaines de secondes, donc un plafond étroit.
    if registre_precedent and registre_precedent != registre \
            and registre_precedent in casier:
        vp, tp = casier[registre_precedent]
        if 0 <= valeur - vp <= plafond(ts - tp):
            return SIGNATURE, (f"valeur du registre précédent {registre_precedent} "
                               f"({valeur} ≈ {vp}) à la bascule")
    connu = casier.get(registre)
    if connu is None:
        return None
    v0, t0 = connu
    # 2. RECUL — un index ne recule jamais, quelle que soit l'horloge.
    if valeur < v0:
        return IMPOSSIBLE, f"recul ({valeur} < {v0})"
    # 3. BOND — jamais sous le plancher, même si l'horloge a reculé (revue c).
    dt = ts - t0
    if valeur - v0 > plafond(max(dt, DT_MIN_S)):
        return IMPOSSIBLE, (f"bond impossible (+{valeur - v0} Wh en {dt:.0f} s, "
                            f"plafond 36 kVA {plafond(max(dt, DT_MIN_S)):.0f} Wh)")
    return None


def juger(casier: dict, registre: str, valeur: int, ts: float,
          registre_precedent: str | None) -> str | None:
    """Le motif de rejet, ou None si la valeur est acceptable. Sans effet de bord."""
    r = _juger(casier, registre, valeur, ts, registre_precedent)
    return r[1] if r else None


def retenir(casier: dict, registre: str, valeur: int, ts: float) -> None:
    casier[registre] = [int(valeur), float(ts)]


def decider(casier: dict, candidats: dict, registre: str, valeur: int, ts: float,
            registre_precedent: str | None) -> tuple[str | None, str | None]:
    """Juge, et tient le casier À JOUR. Rend (motif de rejet, motif de réancrage).

    Acceptée → retenue, et le candidat au réancrage de ce registre est oublié.
    Rejetée comme IMPOSSIBLE → elle devient (ou prolonge) un CANDIDAT
    `{registre: [valeur, ts, n]}`. Au N-ième lot concordant, elle est acceptée :
    c'est le casier qui avait tort (revue b).
    ⓘ Un rejet par SIGNATURE ne compte jamais : le lot suivant, sur le même
      registre, n'y est plus soumis — il suffit à trancher."""
    r = _juger(casier, registre, valeur, ts, registre_precedent)
    if r is None:
        retenir(casier, registre, valeur, ts)
        candidats.pop(registre, None)
        return None, None
    genre, motif = r
    if genre != IMPOSSIBLE:
        return motif, None
    c = candidats.get(registre)
    if c and c[0] <= valeur and (ts <= c[1] or
                                 valeur - c[0] <= plafond(max(ts - c[1], DT_MIN_S))):
        n = c[2] + 1
    else:
        n = 1
    candidats[registre] = [int(valeur), float(ts), n]
    if n >= N_REANCRAGE:
        ancien = casier.get(registre, [None])[0]
        retenir(casier, registre, valeur, ts)
        candidats.pop(registre, None)
        return None, (f"réancré sur {valeur} après {n} lots concordants "
                      f"(valeur retenue jusque-là : {ancien})")
    return motif, None
