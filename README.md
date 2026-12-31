# OsuCoach — Coaching & Analyse Temps Réel pour osu!lazer

Application locale ultra-légère connectée à **tosu** (`ws://127.0.0.1:24050`) combinant un **overlay périphérique 4 métriques** (zéro distraction) et un **moteur de diagnostic Post-Map** avec suivi de progression SQLite.

## Démarrage rapide

Double-cliquez sur **`OsuCoach.vbs`** (zéro fenêtre console) ou **`start.bat`** :
- Si **`tosu.exe`** est déjà présent (`Documents\tosu` ou `data\tosu`), il le démarre silencieusement (sans ouvrir sa page web `:24050`).
- Si **`tosu.exe`** n'est pas encore installé sur le PC, OsuCoach **télécharge automatiquement la dernière release Windows officielle de `tosu`** dans `data/tosu/` en arrière-plan dès le 1er lancement !
- Place une **icône rose osu! dans la barre des tâches** (clic droit pour ouvrir le dashboard, les logs, redémarrer ou quitter proprement), et ouvre uniquement le dashboard :
- **Dashboard Post-Map & Progression** : `http://127.0.0.1:8765/`
- **Overlay Transparent (OBS Browser Source)** : `http://127.0.0.1:8765/overlay`
- **Overlay Fond Noir (fenêtre sans bordure)** : `http://127.0.0.1:8765/overlay?bg=black`
- **Overlay Vertical** : `http://127.0.0.1:8765/overlay?layout=vertical`

Logs disponibles dans `data/logs/osucoach.log` et `data/logs/tosu.log`. Pour arrêter rapidement sans passer par l'icône de la barre des tâches, vous pouvez aussi lancer **`stop.bat`**.

## Fonctionnalités

1. **Connexion tosu (osu!lazer)** : écoute `/websocket/v2` et `/websocket/v2/precise` avec reconnexion automatique, récupération du fichier `.osu` via `/files/beatmap/file` (fallback dossier `files` d'osu!lazer).
2. **Overlay 4 métriques temps réel** :
   - UR glissant (30 dernières notes) + UR global
   - Décalage moyen en ms (`-12 ms TÔT` / `+15 ms TARD` / `SYNC`)
   - Équilibre K1 / K2 (%) + BPM instantané en stream
   - Alerte de dérive tardive (détection de fatigue / stamina)
3. **Diagnostic automatique Post-Map (`Results`)** :
   - Répartition des erreurs par pattern : Jumps, Bursts & Streams (Entrée / Milieu / Sortie), Sliders (sliderbreaks & fins), Reading / AR élevé
   - Diagnostic mécanique : Aim (under-aim / over-aim / latéral) vs Tapping / Notelock + symétrie K1/K2
   - Plan d'action concret : 2 à 3 recommandations chiffrées pour les prochaines maps
   - Sauvegarde SQLite (`data/osucoach.db`) et courbes de progression (Aim, Tapping, Reading, Stamina)
4. **Mode Simulation** : testable sans lancer une partie via les boutons *Simuler (14s)* ou *Démo rapide* du Dashboard.
