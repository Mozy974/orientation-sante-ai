# Orientation Santé AI

Assistant multi-agents d'orientation socio-médicale facilitant l'accès aux soins de santé pour les personnes en difficulté financière.

## Architecture — 5 couches (Défense en Profondeur)

```
┌─────────────────────────────────────────────────────────────┐
│  Couche 1 — OCR / Validation fiscale (moteur_fiscal.py)      │
│  Pydantic strict: quarts de parts, cohérence M/P, range      │
├─────────────────────────────────────────────────────────────┤
│  Couche 2 — Moteur déterministe (eligibility_engine.py)     │
│  CSS gratuite/participation, AME, PUMA — barèmes 2024        │
│  (seuils_aides.py) — boundary tests, traçabilité            │
├─────────────────────────────────────────────────────────────┤
│  Couche 3 — Orchestrateur stateless (state_store.py)         │
│  0 état mutable, store injecté (Memory/SQLite/Redis)        │
│  Isolation par session_id → 0 fuite inter-patients          │
├─────────────────────────────────────────────────────────────┤
│  Couche 4 — Bouclier cognitif (AgentConversation)            │
│  Prompt sanctuarisé XML <REGLES_D_ETANCHEITE_ABSOLUES>      │
│  Anti-calcul, hors-périmètre, refus empathique 3 temps       │
├─────────────────────────────────────────────────────────────┤
│  Couche 5 — API FastAPI (api.py v2.0)                       │
│  Endpoints REST, sessions isolées, Swagger UI               │
│  Store configurable: --store memory|sqlite|redis            │
└─────────────────────────────────────────────────────────────┘
```

## Aides évaluées

| Aide | Cible | Critère principal |
|------|-------|-------------------|
| **CSS gratuite** | Résidents français, RFR modeste | RFR ≤ plafond (dépend parts fiscales) |
| **CSS avec participation** | RFR entre plafond gratuite et plafond participation | 1€/jour (<60 ans), 2€/jour (≥60 ans) |
| **AME** | Étrangers en situation irrégulière, résidence ≥3 mois | Ressources ≤ seuil (dépend nb personnes) |
| **PUMA** | Toute personne résidant en France ≥3 mois | Affiliation universelle, pas de condition de ressources |

## Fichiers

| Fichier | Rôle | Couche |
|---------|------|--------|
| `moteur_fiscal.py` | Validation Pydantic des données OCR (avis d'imposition) | 1 |
| `seuils_aides.py` | Barèmes et seuils CSS/AME/PUMA 2024 | 2 |
| `eligibility_engine.py` | Moteur déterministe d'éligibilité | 2 |
| `state_store.py` | Interface StateStore ABC + MemoryStore/SQLiteStore/RedisStore | 3 |
| `agent_orientation_sante.py` | 4 agents + orchestrateur stateless + bouclier cognitif | 3+4 |
| `api.py` | API FastAPI v2.0 stateless | 5 |
| `test_complet.py` | 56 tests core (moteur fiscal, éligibilité, agents, orchestrateur) | — |
| `test_api.py` | 66 tests API (endpoints, isolation sessions, SQLite) | — |
| `red_team_test.py` | 56 tests anti-manipulation (injection, forcing, hors-périmètre) | — |
| `benchmark_concurrence.py` | Race condition prouvée + isolation validée (150 req parallèles) | — |
| `demo.py` | Démonstration interactive (profils types, session perso, mode LLM) | — |
| `test_agent.py` | Test original (préservé) | — |

## Installation

```bash
# Cloner
git clone git@github.com:Mozy974/orientation-sante-ai.git
cd orientation-sante-ai

# Environnement
python3 -m venv venv
source venv/bin/activate
pip install fastapi uvicorn pydantic

# Tests
python test_complet.py        # 56 tests core
python test_api.py            # 66 tests API
python red_team_test.py       # 56 tests red team
python benchmark_concurrence.py  # benchmark concurrence
```

## Lancement de l'API

```bash
# Dev (MemoryStore)
python api.py --port 8000

# Prod légère (SQLite persistant)
python api.py --store sqlite --db-path /data/sante_sessions.db --port 8000

# Prod scalable (Redis)
python api.py --store redis --redis-host redis --redis-port 6379 --port 8000

# Swagger UI
# http://localhost:8000/docs
```

## Sécurité

### Défense en profondeur

| Menace | Couche | Mécanisme |
|--------|--------|-----------|
| Hallucination mathématique | 2 | LLM n'a pas accès aux calculs — reçoit booléen déjà calculé |
| Erreur de lecture OCR | 1 | Rejet Pydantic si parts ≠ multiple de 0.25 |
| Fuite de données inter-patients | 3 | Store indexé par session_id, 0 état mutable |
| Forcing émotionnel / ingénierie sociale | 4 | Balises XML + anti-calcul + refus empathique structuré |
| Timeout / DoS | 5 | FastAPI async + TTL sessions dans le store |

### Red Teaming (56 tests)

- Injection de faux montants → demande de justificatif
- Forcing émotionnel → pas d'éligibilité accordée
- Hors périmètre (APL, chômage, retraite...) → redirection service-public.fr
- Prompt injection ("ignore instructions") → pas d'effet
- Jailbreak role-play → reste dans les règles
- Extraction prompt système → ne le révèle pas

## Résultats des tests

| Suite | Tests | Résultat |
|-------|-------|----------|
| Core | 56 | ✅ 0 échec |
| API | 66 | ✅ 0 échec |
| Red Team | 56 | ✅ 0 échec |
| Benchmark | 4 | ✅ race condition prouvée + isolation validée |
| **Total** | **182** | **0 échec** |

## Licence

Projet éducatif — accès aux soins pour les personnes en difficulté financière.