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

ⓘ PAS DE RECALAGE AUTOMATIQUE. Un vrai changement de niveau sur un même compteur
  n'existe pas : un compteur remplacé a un NOUVEL ADCO, et la trame de boot qui
  le porte remet ce casier à zéro (`on_recv_boot`). Le casier vit donc par
  compteur, sans dépendre du désappairage (#55).
  ⚠️ Risque résiduel, nommé plutôt que caché : une valeur fausse ACCEPTÉE comme
  première valeur d'un registre, alors qu'aucun autre registre n'est connu (le
  tout premier lot après une remise à zéro), figerait ce registre. Il faudrait
  pour ça une bascule de tarif exactement au démarrage de l'émetteur.

Fonctions PURES sur un casier `{registre: [valeur, ts]}` : aucune E/S, testables
sans radio ni base.
"""

WH_PAR_SECONDE_MAX = 10      # 36 kVA = 36 000 W = 10 Wh/s
MARGE_WH = 1                 # la règle du cloud : +1 Wh d'arrondi


def plafond(dt: float) -> float:
    """Ce qu'un compteur peut consommer en `dt` secondes, au plus."""
    return WH_PAR_SECONDE_MAX * max(0.0, dt) + MARGE_WH


def juger(casier: dict, registre: str, valeur: int, ts: float,
          registre_precedent: str | None) -> str | None:
    """Le motif de rejet, ou None si la valeur est acceptable.

    `registre_precedent` : le registre du dernier lot REÇU, accepté ou non.
    🚨 Pas du dernier ACCEPTÉ : la signature ne doit juger que le PREMIER lot
    après une bascule. Avec le dernier accepté, un faux positif sur un registre
    neuf (deux registres de valeurs voisines) se répéterait à CHAQUE lot tant
    que le tarif ne change pas — des heures d'index perdues. Avec le dernier
    reçu, le lot suivant est sur le même registre, la signature ne s'applique
    plus, et il est jugé sur ses propres mérites. Le lot empoisonné, lui, est
    toujours le premier après la bascule : il reste attrapé."""
    connu = casier.get(registre)
    if connu is not None:
        v0, t0 = connu
        if valeur < v0:
            return f"recul ({valeur} < {v0})"
        if valeur - v0 > plafond(ts - t0):
            return (f"bond impossible (+{valeur - v0} Wh en {ts - t0:.0f} s, "
                    f"plafond 36 kVA {plafond(ts - t0):.0f} Wh)")
        return None
    if registre_precedent and registre_precedent != registre \
            and registre_precedent in casier:
        vp, tp = casier[registre_precedent]
        if 0 <= valeur - vp <= plafond(ts - tp):
            return (f"valeur du registre précédent {registre_precedent} "
                    f"({valeur} ≈ {vp}) sur un registre jamais vu")
    return None


def retenir(casier: dict, registre: str, valeur: int, ts: float) -> None:
    casier[registre] = [int(valeur), float(ts)]
