"""
state_store.py — Interface de persistance abstraite pour l'orchestrateur stateless.

Architecture:

  ┌──────────────────────────────────────────────────┐
  │              StateStore (ABC)                      │
  │   get(session_id) → DossierSante | None           │
  │   save(session_id, dossier) → None                │
  │   delete(session_id) → bool                       │
  │   exists(session_id) → bool                       │
  ├──────────────┬───────────────┬────────────────────┤
  │ MemoryStore  │  SQLiteStore   │  RedisStore       │
  │ (dev/test)   │  (prod légère) │  (prod scalable)  │
  └──────────────┴───────────────┴────────────────────┘

Le store est injecté dans l'OrchestrateurSante via DI (dependency injection).
L'orchestrateur ne connaît que l'interface, pas l'implémentation.

Pour passer de Memory → Redis en production:
    store = RedisStore(host="redis", port=6379, db=0, prefix="sante:")
    orch = OrchestrateurSante(state_store=store)
"""

from __future__ import annotations
import json
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional, Any

from eligibility_engine import DossierSante, AideResultat
from dataclasses import asdict


# ──────────────────────────────────────────────
# Helpers de sérialisation
# ──────────────────────────────────────────────

def dossier_to_dict(dossier: DossierSante) -> dict:
    """Sérialise un DossierSante en dict JSON-compatible."""
    d = asdict(dossier)
    return d


def dict_to_dossier(data: dict) -> DossierSante:
    """Désérialise un dict vers un DossierSante (reconstruction des dataclass imbriquées)."""
    # Reconstruction des AideResultat
    aides = []
    for a in data.get("aides", []):
        aides.append(AideResultat(
            aide=a["aide"],
            nom=a["nom"],
            eligible=a["eligible"],
            modalite=a["modalite"],
            details=a.get("details", {}),
            motif_refus=a.get("motif_refus"),
            demarche=a.get("demarche", ""),
            documents_requis=a.get("documents_requis", []),
        ))

    return DossierSante(
        rfr=data["rfr"],
        nombre_parts=data["nombre_parts"],
        situation_famille=data["situation_famille"],
        annee_revenus=data["annee_revenus"],
        age_beneficiaire=data.get("age_beneficiaire", 35),
        nb_beneficiaires_foyer=data.get("nb_beneficiaires_foyer", 1),
        situation_reguliere=data.get("situation_reguliere", True),
        residence_stable=data.get("residence_stable", True),
        dept_residence=data.get("dept_residence", ""),
        aides=aides,
        recommendations=data.get("recommendations", []),
        valide=data.get("valide", True),
        erreurs=data.get("erreurs", []),
    )


def dossier_to_json(dossier: DossierSante) -> str:
    """Sérialise en JSON string."""
    return json.dumps(dossier_to_dict(dossier), ensure_ascii=False, default=str)


def json_to_dossier(raw: str) -> DossierSante:
    """Désérialise depuis JSON string."""
    return dict_to_dossier(json.loads(raw))


# ──────────────────────────────────────────────
# Interface abstraite
# ──────────────────────────────────────────────

class StateStore(ABC):
    """
    Interface de persistance pour l'orchestrateur stateless.
    
    Contrat:
    - get(session_id) retourne le DossierSante ou None si inexistant.
    - save(session_id, dossier) persiste le dossier (create or update).
    - delete(session_id) supprime la session. Retourne True si supprimé.
    - exists(session_id) retourne True si la session existe.
    - clear() nettoie toutes les sessions (utile pour les tests).
    """

    @abstractmethod
    def get(self, session_id: str) -> Optional[DossierSante]:
        ...

    @abstractmethod
    def save(self, session_id: str, dossier: DossierSante) -> None:
        ...

    @abstractmethod
    def delete(self, session_id: str) -> bool:
        ...

    @abstractmethod
    def exists(self, session_id: str) -> bool:
        ...

    @abstractmethod
    def clear(self) -> None:
        ...

    @abstractmethod
    def count(self) -> int:
        ...


# ──────────────────────────────────────────────
# MemoryStore — Dev/Test
# ──────────────────────────────────────────────

class MemoryStore(StateStore):
    """
    Stockage en mémoire (dict thread-safe).
    Adapté pour le développement et les tests unitaires.
    NE SURVIT PAS à un redémarrage du processus.
    """

    def __init__(self, max_sessions: int = 10000):
        self._data: dict[str, str] = {}  # session_id → JSON
        self._lock = threading.Lock()
        self._max = max_sessions

    def get(self, session_id: str) -> Optional[DossierSante]:
        with self._lock:
            raw = self._data.get(session_id)
        return json_to_dossier(raw) if raw else None

    def save(self, session_id: str, dossier: DossierSante) -> None:
        with self._lock:
            if len(self._data) >= self._max and session_id not in self._data:
                # Éviction du plus ancien (FIFO)
                oldest = next(iter(self._data))
                del self._data[oldest]
            self._data[session_id] = dossier_to_json(dossier)

    def delete(self, session_id: str) -> bool:
        with self._lock:
            return self._data.pop(session_id, None) is not None

    def exists(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._data

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def count(self) -> int:
        with self._lock:
            return len(self._data)


# ──────────────────────────────────────────────
# SQLiteStore — Production légère (fichier local)
# ──────────────────────────────────────────────

class SQLiteStore(StateStore):
    """
    Stockage persistant SQLite.
    Survit au redémarrage du processus. Thread-safe via check_same_thread=False + verrou.
    
    Usage:
        store = SQLiteStore("/data/sante_sessions.db")
        # ou en mémoire pour les tests:
        store = SQLiteStore(":memory:")
    """

    def __init__(self, db_path: str = ":memory:", ttl_seconds: int = 86400):
        self._db_path = db_path
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        self._conn.commit()

    def get(self, session_id: str) -> Optional[DossierSante]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT data FROM sessions WHERE session_id = ?", (session_id,)
            )
            row = cur.fetchone()
        if row:
            return json_to_dossier(row[0])
        return None

    def save(self, session_id: str, dossier: DossierSante) -> None:
        now = time.time()
        raw = dossier_to_json(dossier)
        with self._lock:
            self._conn.execute(
                """INSERT INTO sessions (session_id, data, created_at, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET data = ?, updated_at = ?""",
                (session_id, raw, now, now, raw, now)
            )
            self._conn.commit()

    def delete(self, session_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM sessions WHERE session_id = ?", (session_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def exists(self, session_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            )
            return cur.fetchone() is not None

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sessions")
            self._conn.commit()

    def count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM sessions")
            return cur.fetchone()[0]

    def cleanup_expired(self) -> int:
        """Supprime les sessions expirées (TTL). Retourne le nombre supprimé."""
        threshold = time.time() - self._ttl
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM sessions WHERE updated_at < ?", (threshold,)
            )
            self._conn.commit()
            return cur.rowcount


# ──────────────────────────────────────────────
# RedisStore — Production scalable
# ──────────────────────────────────────────────

class RedisStore(StateStore):
    """
    Stockage Redis pour la production multi-instance.
    
    Nécessite: pip install redis
    
    Usage:
        store = RedisStore(host="redis", port=6379, db=0, key_prefix="sante:", ttl=86400)
    
    Avantages:
    - Partagé entre plusieurs workers/processus FastAPI
    - TTL automatique (expiration des sessions)
    - Haute performance
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        db: int = 0,
        password: Optional[str] = None,
        key_prefix: str = "sante:",
        ttl: int = 86400,  # 24h
    ):
        try:
            import redis
        except ImportError:
            raise ImportError(
                "RedisStore nécessite le paquet 'redis'. Installez-le: pip install redis"
            )
        self._redis = redis.Redis(
            host=host, port=port, db=db, password=password,
            decode_responses=True,
        )
        self._prefix = key_prefix
        self._ttl = ttl

    def _key(self, session_id: str) -> str:
        return f"{self._prefix}{session_id}"

    def get(self, session_id: str) -> Optional[DossierSante]:
        raw = self._redis.get(self._key(session_id))
        return json_to_dossier(raw) if raw else None

    def save(self, session_id: str, dossier: DossierSante) -> None:
        self._redis.setex(
            self._key(session_id),
            self._ttl,
            dossier_to_json(dossier),
        )

    def delete(self, session_id: str) -> bool:
        return self._redis.delete(self._key(session_id)) > 0

    def exists(self, session_id: str) -> bool:
        return self._redis.exists(self._key(session_id)) > 0

    def clear(self) -> None:
        # Supprime toutes les clés avec le prefix
        keys = self._redis.keys(f"{self._prefix}*")
        if keys:
            self._redis.delete(*keys)

    def count(self) -> int:
        return len(self._redis.keys(f"{self._prefix}*"))

    def ping(self) -> bool:
        """Vérifie la connexion Redis."""
        try:
            return self._redis.ping()
        except Exception:
            return False