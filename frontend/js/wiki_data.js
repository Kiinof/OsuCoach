/**
 * Glossaire technique osu!lazer / OsuCoach — Définitions claires, repères chiffrés et conseils pratiques.
 */
window.OSU_WIKI_ENTRIES = [
  // ==================== RYTHME & TIMING ====================
  {
    id: "ur",
    term: "Unstable Rate (UR)",
    alias: "UR Global",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "Mesure la régularité de tes frappes dans le temps (10 × l'écart-type de tes hit errors). Plus l'UR est BAS, plus tes clics sont réguliers et groupés — même si ton offset moyen n'est pas à 0 ms.",
    scale: "< 90 Élite · 90–130 Très bon · 130–170 Correct · > 180 Dispersé",
    tip: "Pour faire baisser ton UR, joue 10 min en début de séance sur des maps 0.4★ sous ton niveau max en te concentrant uniquement sur le son des hitsounds.",
  },
  {
    id: "ur30",
    term: "UR 30 (Glissant)",
    alias: "Rolling UR",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "C'est ton Unstable Rate calculé uniquement sur tes 30 dernières notes en temps réel. Contrairement à l'UR global, il réagit tout de suite quand tu rentres dans un stream ou que tu te crispes.",
    scale: "Affiche la stabilité instantanée pendant la map",
    tip: "Surveille-le sur l'overlay après un passage rapide : s'il explose soudainement, c'est ce pattern précis qui fait chuter ta précision.",
  },
  {
    id: "offset",
    term: "Offset moyen (Décalage)",
    alias: "Mean Offset (ms)",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "Indique si tu cliques en moyenne trop tôt (valeur négative, ex. -12 ms en cyan) ou trop tard (valeur positive, ex. +14 ms en orange) par rapport au moment exact de la note.",
    scale: "-4 à +4 ms = Parfaitement centré (SYNC)",
    tip: "Si ton UR est bon (< 140) mais que ton offset moyen est toujours à -15 ms ou +15 ms sur toutes les maps, ajuste l'offset audio global dans osu!lazer.",
  },
  {
    id: "rushing",
    term: "Rushing (Clics trop tôt / Early)",
    alias: "Early / Anticipation",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "Tendance à frapper les notes en avance (offset négatif). Très fréquent quand on lit les cercles trop vite visuellement ou qu'on stresse sur un burst/jump rapide.",
    scale: "Zone gauche de la barre Hit Error (bleu/cyan)",
    tip: "Monte légèrement le volume des hitsounds (ou baisse un peu le son de la musique) et force-toi à attendre le temps musical au lieu de cliquer dès que le cercle apparaît.",
  },
  {
    id: "late",
    term: "Retard (Clics trop tard / Late)",
    alias: "Late / Dragging",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "Tendance à frapper les notes après le temps exact (offset positif). Arrive souvent par fatigue, manque de vitesse sur un BPM élevé, ou lecture un peu tardive sur un AR rapide.",
    scale: "Zone droite de la barre Hit Error (orange/ambre)",
    tip: "Déclenche ton clic plus franchement dès que le curseur se pose sur le cercle, et vérifie si tu ne joues pas un BPM légèrement au-dessus de ta zone de confort.",
  },
  {
    id: "drift",
    term: "Dérive (Drift / Fatigue Stamina)",
    alias: "Dérive tardive",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "Mesure si ton timing glisse progressivement vers le retard entre le début et la fin d'une séquence rapide ou de la map. C'est le meilleur indicateur objectif de fatigue musculaire.",
    scale: "STABLE (< +7 ms) · FATIGUE (+7 à +11 ms) · DÉRIVE (> +11 ms)",
    tip: "Dès que la dérive apparaît, relâche la crispation dans les doigts et l'avant-bras pendant les sliders longs et les breaks.",
  },
  {
    id: "od",
    term: "OD (Overall Difficulty) & Fenêtres",
    alias: "Hit Windows 300 / 100 / 50",
    category: "timing",
    catLabel: "Rythme & Timing",
    summary:
      "Définit la tolérance en millisecondes pour obtenir un 300, un 100 ou un 50. Plus l'OD est élevé, plus la fenêtre du 300 est étroite et exigeante.",
    scale: "OD 7 = ±37.5 ms · OD 8 = ±31.5 ms · OD 9 = ±25.5 ms · OD 10 = ±19.5 ms",
    tip: "Si tu fais beaucoup de 100 « limites » (proches du 300) sur OD 9+, tu es tout près d'un gros gain d'accuracy sans changer de vitesse.",
  },

  // ==================== AIM & CURSEUR ====================
  {
    id: "under_aim",
    term: "Under-aim",
    alias: "Curseur trop court",
    category: "aim",
    catLabel: "Aim & Curseur",
    summary:
      "Ton curseur s'arrête AVANT d'avoir atteint le cercle cible sur un jump (mouvement trop court) : tu cliques alors que tu es encore sur la trajectoire entre la note précédente et la nouvelle.",
    scale: "Détecté géométriquement par projection sur l'axe du jump",
    tip: "Pousse volontairement ton mouvement 10 % plus loin jusqu'au centre du chiffre au lieu de cliquer dès que tu « penses » être arrivé.",
  },
  {
    id: "over_aim",
    term: "Over-aim",
    alias: "Dépassement de cible",
    category: "aim",
    catLabel: "Aim & Curseur",
    summary:
      "L'inverse de l'under-aim : ton curseur va TROP LOIN et dépasse le cercle cible avant ou au moment du clic. Souvent lié à un geste trop brusque ou une sensibilité trop élevée.",
    scale: "Fréquent sur les grands jumps rapides ou changements d'angle",
    tip: "Travaille l'arrêt net du curseur (snap) sur chaque cercle ; si ça arrive sur toutes tes maps, teste une zone tablette un peu plus grande ou une sensibilité souris légèrement plus basse.",
  },
  {
    id: "off_axis",
    term: "Latéral / Off-axis",
    alias: "Hors axe",
    category: "aim",
    catLabel: "Aim & Curseur",
    summary:
      "Le miss ne vient ni d'un manque de distance (under-aim) ni d'un dépassement (over-aim), mais d'une trajectoire courbe ou décalée sur le côté de la ligne droite vers la cible.",
    scale: "Souvent visible sur les triangles, étoiles et jumps diagonaux",
    tip: "Entraîne-toi sur des maps à angles variés en gardant un tracé tendu et direct d'un cercle à l'autre.",
  },
  {
    id: "center_aim",
    term: "Centrage curseur & Edge-hits",
    alias: "% du rayon · Clics sur les bords",
    category: "aim",
    catLabel: "Aim & Curseur",
    summary:
      "Indique à quelle distance moyenne du centre du cercle tu cliques (en % du rayon) sur toutes tes notes touchées. Un « edge-hit » est un clic validé dans les 20 % extérieurs du cercle — à deux doigts du miss.",
    scale: "< 45% = Aim très centré · > 24% d'edge-hits = Marge risquée",
    tip: "Même sans miss, réduire tes edge-hits rend tes Full Combo beaucoup plus réguliers sur des CS plus élevés.",
  },
  {
    id: "tap_aim_sync",
    term: "Sync Aim ↔ Tap",
    alias: "Synchronisation curseur / clic",
    category: "aim",
    catLabel: "Aim & Curseur",
    summary:
      "Mesure le délai (en ms) entre le moment où ton curseur entre dans le cercle et l'instant où tu cliques. Positif = ton curseur est déjà en place avant le clic (sûr). Négatif = tu cliques avant d'arriver.",
    scale: "+5 à +35 ms = Idéal · < 0 ms = Clic trop précoce par rapport à l'aim",
    tip: "Si la valeur est négative, ralentis légèrement le déclenchement de ton doigt sur les grands jumps pour laisser le curseur arriver.",
  },
  {
    id: "cs",
    term: "CS (Circle Size) & Rayon CR",
    alias: "Taille des cercles (px)",
    category: "aim",
    catLabel: "Aim & Curseur",
    summary:
      "Détermine la taille des cercles sur le terrain osu! (512×384 px). Plus le CS est élevé, plus les cercles sont petits et demandent un micro-aim précis. Le CR est le rayon exact du cercle en pixels.",
    scale: "CS 3.5 ≈ 39 px · CS 4.0 ≈ 36.5 px · CS 5.0 ≈ 32 px · CS 6.0 ≈ 27.5 px",
    tip: "Avec le mod HR (Hard Rock), le CS augmente de 30 % — pense à t'échauffer sur CS 4.5–5.0 avant de jouer HR.",
  },

  // ==================== PATTERNS & LECTURE ====================
  {
    id: "jumps",
    term: "Jumps",
    alias: "Sauts espacés",
    category: "patterns",
    catLabel: "Patterns & Maps",
    summary:
      "Enchaînements de cercles très espacés sur l'écran (souvent en rythme 1/2 temps) qui demandent des déplacements rapides et précis du curseur (snaps).",
    scale: "Sollicite surtout l'Aim et la synchro Aim ↔ Tap",
    tip: "Regarde chaque cercle jusqu'au moment où tu le frappes au lieu de sauter trop tôt des yeux vers le suivant.",
  },
  {
    id: "burst_stream",
    term: "Bursts & Streams",
    alias: "Enchaînements 1/4 temps",
    category: "patterns",
    catLabel: "Patterns & Maps",
    summary:
      "Suites rapides de cercles très rapprochés en doubles-croches (1/4 temps) où il faut alterner K1 et K2. Un « burst » compte généralement 3 à 9 notes ; un « stream » en compte 10 ou plus.",
    scale: "Découpés ici en Entrée / Milieu / Sortie pour cibler la faille",
    tip: "L'Entrée teste la transition jump→burst, le Milieu teste la tenue de BPM/stamina, et la Sortie teste le contrôle pour ne pas sur-taper la dernière note.",
  },
  {
    id: "sliders",
    term: "Sliders, Sliderbreak (SB) & Fins",
    alias: "SB · Slider ends",
    category: "patterns",
    catLabel: "Patterns & Maps",
    summary:
      "Un Sliderbreak (SB) arrive quand tu rates la tête ou un tick interne d'un slider : ça casse ton combo comme un miss. Une « fin lâchée » arrive quand tu relâches la touche un peu trop tôt avant le dernier tick (donne un 100 au lieu d'un 300, sans casser le combo).",
    scale: "0 SB et > 95% de fins tenues = Suivi très propre",
    tip: "Garde la touche appuyée une fraction de seconde de plus jusqu'au bout du slider au lieu d'anticiper le saut vers la note suivante.",
  },
  {
    id: "ar",
    term: "AR (Approach Rate) & Reading",
    alias: "Vitesse d'apparition / Lecture",
    category: "patterns",
    catLabel: "Patterns & Maps",
    summary:
      "L'AR contrôle la vitesse à laquelle les cercles d'approche se referment. Un AR bas (8–8.8) affiche beaucoup de cercles à la fois (lecture dense) ; un AR haut (9.5–10.3) laisse très peu de temps de réaction.",
    scale: "AR 8 = 750 ms · AR 9 = 600 ms · AR 9.5 = 525 ms · AR 10 = 450 ms",
    tip: "Le Reading ne consiste pas seulement à réagir vite sur AR 10, mais aussi à lire proprement des rythmes complexes et changements de tempo.",
  },
  {
    id: "diffspike",
    term: "Diffspike",
    alias: "Pic de difficulté",
    category: "patterns",
    catLabel: "Patterns & Maps",
    summary:
      "Passage beaucoup plus difficile que le reste de la map (souvent au refrain ou dans le dernier tiers), où se concentrent la majorité des miss et des 100.",
    scale: "Visible directement dans les hotspots de la Timeline grand format",
    tip: "Utilise le mode Practice sur le diffspike à 0.9× puis 1.0× plutôt que de recommencer toute la map depuis le début.",
  },

  // ==================== TAPPING & STAMINA ====================
  {
    id: "singletap",
    term: "Single-tap / Hybride / Alternance",
    alias: "Styles de tapping (K1 / K2)",
    category: "tapping",
    catLabel: "Tapping & Stamina",
    summary:
      "En Single-tap, tu tapes presque toutes les notes simples et jumps avec un seul doigt (ex. K1) et tu n'utilises K2 que pour les bursts/streams. En Alternance (Full-Alt), tu alternes K1/K2 sur chaque note. Hybride mélange les deux.",
    scale: "Les 3 styles sont 100 % valides jusqu'au niveau top mondial !",
    tip: "Le single-tap n'est PAS un défaut : beaucoup de joueurs top monde jouent en single-tap. Travaille simplement ton aisance sur l'entrée des bursts avec K2.",
  },
  {
    id: "overstreaming",
    term: "Overstreaming & Understreaming",
    alias: "Trop vite / Trop lent en stream",
    category: "tapping",
    catLabel: "Tapping & Stamina",
    summary:
      "Overstreaming = tu tapes plus vite que le BPM du stream (offsets négatifs croissants -> 100/50 tôt). Understreaming = tu tapes trop lentement (offsets positifs croissants -> 100/50 tard puis notelock).",
    scale: "Visible sur l'offset des segments Milieu / Sortie des streams",
    tip: "En overstreaming, freine consciemment tes doigts en écoutant le tempo. En understreaming, entraîne-toi sur des bursts courts 10 BPM en dessous avant de remonter.",
  },
  {
    id: "notelock",
    term: "Notelock",
    alias: "Blocage en chaîne",
    category: "tapping",
    catLabel: "Tapping & Stamina",
    summary:
      "Phénomène où rater une note dans un stream ou un motif dense t'empêche de toucher les suivantes tant que la première n'a pas expiré, déclenchant une cascade de 3 à 5 miss d'affilée.",
    scale: "Repéré quand plusieurs miss tombent en moins de 250 ms dans un stream",
    tip: "Si tu sens un notelock démarrer, ne martèle pas en panique : fais une micro-coupure et raccroche le stream 1 ou 2 notes plus loin.",
  },
  {
    id: "fingerlock",
    term: "Fingerlock",
    alias: "Doigts emmêlés",
    category: "tapping",
    catLabel: "Tapping & Stamina",
    summary:
      "Moment où tes doigts se désynchronisent pendant un burst, un triple ou un changement de rythme (tu appuies deux fois sur le même doigt ou les deux en même temps), produisant souvent des 50 ou un miss.",
    scale: "Souvent trahi par des 50 isolés sur des patterns rapides",
    tip: "Isole les triples (3 notes) et quintuples (5 notes) lentement pour réapprendre l'ordre net K1-K2-K1 sans crispation.",
  },
  {
    id: "hold_time",
    term: "Temps d'appui (Hold Time)",
    alias: "Durée moyenne d'appui (ms)",
    category: "tapping",
    catLabel: "Tapping & Stamina",
    summary:
      "Durée moyenne pendant laquelle ta touche reste enfoncée sur chaque frappe. Un temps d'appui très long (> 95 ms) sur des maps rapides traduit souvent une crispation qui bride ta vitesse et ta stamina.",
    scale: "35–75 ms = Léger et fluide · > 95 ms à haut BPM = Crispation",
    tip: "Cherche des frappes légères et rebondissantes sur tes touches plutôt que d'écraser le clavier au fond.",
  },

  // ==================== SCORES & MODS ====================
  {
    id: "judgments",
    term: "Jugements 300 / 100 / 50 / Miss",
    alias: "Précision (Accuracy)",
    category: "scores",
    catLabel: "Scores & Mods",
    summary:
      "Chaque note rapporte 300 (cyan = parfait), 100 (vert = un peu décalé ou fin de slider lâchée), 50 (orange = très décalé) ou Miss (rouge = raté). L'Accuracy est la moyenne pondérée de tous ces jugements.",
    scale: "300 = 100% · 100 = 33.3% · 50 = 16.7% · Miss = 0%",
    tip: "Un seul 50 fait perdre presque autant de précision que deux 100 : supprimer les 50 est un moyen très rapide de gagner 1–2 % d'acc.",
  },
  {
    id: "ranks",
    term: "Rangs (SS / S / A / B / C / D)",
    alias: "Grades osu!lazer",
    category: "scores",
    catLabel: "Scores & Mods",
    summary:
      "Note finale attribuée par osu!lazer à la fin de la map selon ton accuracy et tes miss (SS = 100 %, S = ≥ 95 % sans miss, A = ≥ 90 %, B = ≥ 80 %, C = ≥ 70 %, D = < 70 %). Les versions argentées (SH / SSH) apparaissent avec HD ou FL.",
    scale: "SS/S Or · A Vert · B Cyan · C Violet · D Rouge",
    tip: "OsuCoach affiche toujours le vrai rang officiel remonté par osu!lazer.",
  },
  {
    id: "pp_choke",
    term: "PP (Actuel / FC) & Choke",
    alias: "Performance Points",
    category: "scores",
    catLabel: "Scores & Mods",
    summary:
      "Les PP mesurent la valeur compétitive de ton score selon la difficulté de la map, ton accuracy et tes miss. « PP FC » indique ce que le score aurait valu en Full Combo (0 miss). Un « choke » est un run quasi parfait gâché par 1–2 miss.",
    scale: "Affiché dans le Hero dès que tosu calcule les PP",
    tip: "Si l'écart entre PP actuel et PP FC est gros avec seulement 1–2 miss, la map est clairement à ta portée en FC.",
  },
  {
    id: "mods",
    term: "Mods osu! (NM, DT, HR, HD, EZ, HT, FL)",
    alias: "Modificateurs de partie",
    category: "scores",
    catLabel: "Scores & Mods",
    summary:
      "NM = NoMod (normal). DT/NC = Double Time (vitesse ×1.5, BPM/AR/OD augmentés). HR = Hard Rock (cercles plus petits, AR/OD plus durs, map inversée). HD = Hidden (cercles qui disparaissent). HT = Half Time (×0.75). EZ = Easy. FL = Flashlight.",
    scale: "Badges inclinés colorés visibles dans le Hero et l'historique",
    tip: "OsuCoach recalcule automatiquement les vrais AR/CS/OD/BPM effectifs quand tu joues avec DT, HT ou HR.",
  },
  {
    id: "pb",
    term: "PB (Personal Best)",
    alias: "Record personnel",
    category: "scores",
    catLabel: "Scores & Mods",
    summary:
      "Ton meilleur score enregistré sur une map précise dans l'onglet « Mes Maps » (meilleure Accuracy, meilleur UR ou meilleur Combo max), signalé par un badge doré PB.",
    scale: "Suivi automatiquement essai après essai dans Mes Maps",
    tip: "Compare ton dernier essai à ton PB et à ton 1er essai pour mesurer tes vrais progrès concrets.",
  },
];
