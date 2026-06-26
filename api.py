"""
api.py — API web FastAPI pour le système multi-agents d'orientation santé.

Architecture STATELESS:
  - Aucun état mutable partagé entre les requêtes.
  - Chaque session est isolée par session_id dans un StateStore.
  - L'orchestrateur ne stocke rien en mémoire d'instance.
  - Le store est injecté (DI): MemoryStore (dev), SQLiteStore (prod), RedisStore (scale).

Endpoints:
  GET  /                                  — Health check
  GET  /api/aides                          — Liste des aides
  GET  /api/seuils                         — Barèmes en vigueur
  POST /api/validation-fiscale             — Valide des données OCR
  POST /api/eligibilite                    — Pipeline complet (stateless one-shot)
  POST /api/eligibilite/css                — Évaluation CSS seule
  POST /api/orientation                    — Parcours de soins
  POST /api/session                        — Crée une session persistée
  POST /api/conversation                   — Chat (stateful via store, stateless via instance)
  DELETE /api/session/{session_id}         — Supprime une session
  GET  /api/docs                           — Swagger UI

Lancement:
  python api.py                                    # MemoryStore (dev)
  python api.py --store sqlite --db ./sessions.db  # SQLiteStore (prod légère)
  uvicorn api:app --reload --port 8000             # mode dev
"""

from __future__ import annotations
import argparse
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from contextlib import asynccontextmanager

from moteur_fiscal import valider_extraction_fiscale
from eligibility_engine import EligibilityEngine, DossierSante, dossier_depuis_validation
from seuils_aides import (
    BaremeCSS, BaremeAME, BaremePUMA, PASS_ANNUEL_2024, PASS_MENSUEL_2024,
    AIDES_COMPLEMENTAIRES, css_participation_annuelle,
)
from agent_orientation_sante import (
    OrchestrateurSanteStateless, AgentConversation, AgentOrientation,
    AgentEligibilite, ollama_call,
)
from state_store import (
    StateStore, MemoryStore, SQLiteStore,
    dossier_to_dict, dict_to_dossier,
)


# ──────────────────────────────────────────────
# Schémas Pydantic (Request/Response)
# ──────────────────────────────────────────────

class DonneesFiscalesInput(BaseModel):
    """Données extraites d'un avis d'imposition (simule la sortie OCR)."""
    revenu_fiscal_de_reference: int = Field(..., ge=0)
    nombre_de_parts_fiscales: float = Field(..., gt=0)
    situation_du_foyer: str = Field(...)
    annee_des_revenus: int = Field(..., ge=2020, le=2030)


class ContexteUtilisateur(BaseModel):
    """Contexte personnel du demandeur."""
    age_beneficiaire: int = Field(default=35, ge=0, le=120)
    nb_beneficiaires_foyer: int = Field(default=1, ge=1, le=20)
    situation_reguliere: bool = True
    residence_stable: bool = True
    dept_residence: str = Field(default="", max_length=3)


class EligibiliteRequest(BaseModel):
    """Requête: données fiscales + contexte."""
    donnees_fiscales: DonneesFiscalesInput
    contexte: ContexteUtilisateur = ContexteUtilisateur()


class ConversationRequest(BaseModel):
    """Requête de conversation."""
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: Optional[str] = None
    donnees_fiscales: Optional[DonneesFiscalesInput] = None
    contexte: Optional[ContexteUtilisateur] = None


class SessionRequest(BaseModel):
    """Crée une session persistée."""
    donnees_fiscales: DonneesFiscalesInput
    contexte: ContexteUtilisateur = ContexteUtilisateur()
    session_id: Optional[str] = None  # Optionnel: utilisation d'un session_id custom (ex: WhatsApp)
    mode_conversation: str = Field(default="local")  # "local" ou "llm"


class AideResultatSchema(BaseModel):
    aide: str
    nom: str
    eligible: bool
    modalite: str
    details: dict = {}
    motif_refus: Optional[str] = None
    demarche: str = ""
    documents_requis: list[str] = []


class DossierSanteSchema(BaseModel):
    rfr: int
    nombre_parts: float
    situation_famille: str
    annee_revenus: int
    age_beneficiaire: int
    nb_beneficiaires_foyer: int
    situation_reguliere: bool
    residence_stable: bool
    dept_residence: str
    aides: list[AideResultatSchema] = []
    recommendations: list[str] = []
    valide: bool = True
    erreurs: list[str] = []


class ParcoursSchema(BaseModel):
    aide_prioritaire: Optional[str] = None
    parcours: list[str] = []
    recommandations: list[str] = []
    aides_secondaires: list[dict] = []


class EligibiliteResponse(BaseModel):
    succes: bool
    dossier: Optional[DossierSanteSchema] = None
    parcours: Optional[ParcoursSchema] = None
    erreurs: list[str] = []
    timestamp: str = ""


class ConversationResponse(BaseModel):
    reponse: str
    session_id: Optional[str] = None
    timestamp: str = ""


class SessionResponse(BaseModel):
    session_id: str
    intro: str
    timestamp: str = ""


class ValidationFiscaleResponse(BaseModel):
    valide: bool
    donnees: Optional[dict] = None
    erreur_code: Optional[str] = None
    messages_erreur: list[str] = []


class HealthResponse(BaseModel):
    status: str
    version: str
    store_type: str
    sessions_count: int
    endpoints: list[str]
    timestamp: str = ""


# ──────────────────────────────────────────────
# Factory: choix du store selon l'environnement
# ──────────────────────────────────────────────

def create_store(store_type: str = "memory", **kwargs) -> StateStore:
    """
    Factory pour créer le store de persistance.
    
    Args:
        store_type: "memory", "sqlite", "redis"
        **kwargs: arguments spécifiques au store
    """
    if store_type == "memory":
        return MemoryStore(max_sessions=kwargs.get("max_sessions", 10000))
    elif store_type == "sqlite":
        return SQLiteStore(
            db_path=kwargs.get("db_path", ":memory:"),
            ttl_seconds=kwargs.get("ttl", 86400),
        )
    elif store_type == "redis":
        return RedisStore(
            host=kwargs.get("host", "localhost"),
            port=kwargs.get("port", 6379),
            db=kwargs.get("db", 0),
            password=kwargs.get("password"),
            key_prefix=kwargs.get("key_prefix", "sante:"),
            ttl=kwargs.get("ttl", 86400),
        )
    else:
        raise ValueError(f"Store type inconnu: {store_type}")


# ──────────────────────────────────────────────
# App FastAPI
# ──────────────────────────────────────────────

# Variables globales (configurées au startup)
_state_store: Optional[StateStore] = None
_orchestrator: Optional[OrchestrateurSanteStateless] = None
_engine = EligibilityEngine()
_agent_orientation = AgentOrientation()


def configure(store: StateStore, mode_conversation: str = "local", llm_call=None):
    """Configure les singletons globaux. À appeler au startup."""
    global _state_store, _orchestrator
    _state_store = store
    _orchestrator = OrchestrateurSanteStateless(
        state_store=store,
        mode_conversation=mode_conversation,
        llm_call=llm_call,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup auto — lit les variables d'environnement (Docker-compatible)
    if _orchestrator is None:
        store_type = os.environ.get("STORE_TYPE", "memory")
        if store_type == "redis":
            store = create_store("redis",
                host=os.environ.get("REDIS_HOST", "localhost"),
                port=int(os.environ.get("REDIS_PORT", 6379)),
                password=os.environ.get("REDIS_PASSWORD", ""),
            )
        elif store_type == "sqlite":
            store = create_store("sqlite",
                db_path=os.environ.get("DB_PATH", ":memory:"),
            )
        else:
            store = create_store("memory")
        configure(store)
    print(f"🚀 API d'orientation santé démarrée (store: {type(_state_store).__name__})")
    yield
    print("⏹️  API arrêtée")


app = FastAPI(
    title="API d'Orientation Santé",
    description="""
    API multi-agents STATELESS facilitant l'accès aux soins pour les personnes
    en difficulté financière.

    ## Architecture:
    - **Stateless**: aucune variable d'instance mutable. Chaque session est isolée.
    - **Persistance injectable**: MemoryStore (dev), SQLiteStore (prod), RedisStore (scale).
    - **Thread-safe**: les requêtes concurrentes n'interfèrent pas.

    ## Aides évaluées:
    - **CSS** — Complémentaire Santé Solidaire (gratuite ou avec participation)
    - **AME** — Aide Médicale de l'État (personnes en situation irrégulière)
    - **PUMA** — Protection Universelle Maladie (affiliation universelle)
    """,
    version="2.0.0",
    lifespan=lifespan,
)


# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_dossier_schema(dossier: DossierSante) -> DossierSanteSchema:
    return DossierSanteSchema(
        rfr=dossier.rfr,
        nombre_parts=dossier.nombre_parts,
        situation_famille=dossier.situation_famille,
        annee_revenus=dossier.annee_revenus,
        age_beneficiaire=dossier.age_beneficiaire,
        nb_beneficiaires_foyer=dossier.nb_beneficiaires_foyer,
        situation_reguliere=dossier.situation_reguliere,
        residence_stable=dossier.residence_stable,
        dept_residence=dossier.dept_residence,
        aides=[
            AideResultatSchema(
                aide=a.aide, nom=a.nom, eligible=a.eligible,
                modalite=a.modalite, details=a.details,
                motif_refus=a.motif_refus, demarche=a.demarche,
                documents_requis=a.documents_requis,
            ) for a in dossier.aides
        ],
        recommendations=dossier.recommendations,
        valide=dossier.valide,
        erreurs=dossier.erreurs,
    )


def _build_dossier(req: EligibiliteRequest) -> DossierSante:
    df = req.donnees_fiscales
    ctx = req.contexte
    return DossierSante(
        rfr=df.revenu_fiscal_de_reference,
        nombre_parts=df.nombre_de_parts_fiscales,
        situation_famille=df.situation_du_foyer,
        annee_revenus=df.annee_des_revenus,
        age_beneficiaire=ctx.age_beneficiaire,
        nb_beneficiaires_foyer=ctx.nb_beneficiaires_foyer,
        situation_reguliere=ctx.situation_reguliere,
        residence_stable=ctx.residence_stable,
        dept_residence=ctx.dept_residence,
    )


def _donnees_to_dict(df: DonneesFiscalesInput) -> dict:
    return {
        "revenu_fiscal_de_reference": df.revenu_fiscal_de_reference,
        "nombre_de_parts_fiscales": df.nombre_de_parts_fiscales,
        "situation_du_foyer": df.situation_du_foyer,
        "annee_des_revenus": df.annee_des_revenus,
    }


# ──────────────────────────────────────────────
# ENDPOINTS
# ──────────────────────────────────────────────

@app.get("/", response_model=HealthResponse, tags=["Système"])
async def health():
    """Health check."""
    return HealthResponse(
        status="ok",
        version="2.0.0",
        store_type=type(_state_store).__name__ if _state_store else "none",
        sessions_count=_state_store.count() if _state_store else 0,
        endpoints=[
            "GET /api/aides",
            "GET /api/seuils",
            "POST /api/validation-fiscale",
            "POST /api/eligibilite",
            "POST /api/eligibilite/css",
            "POST /api/orientation",
            "POST /api/session",
            "POST /api/conversation",
            "DELETE /api/session/{session_id}",
        ],
        timestamp=_now(),
    )


@app.get("/api/aides", tags=["Référentiel"])
async def lister_aides():
    """Liste toutes les aides santé disponibles."""
    return AIDES_COMPLEMENTAIRES


@app.get("/api/seuils", tags=["Référentiel"])
async def lister_seuils():
    """Barèmes et seuils en vigueur."""
    bareme_css = BaremeCSS()
    bareme_ame = BaremeAME()
    bareme_puma = BaremePUMA()
    return {
        "pass_annuel_2024": PASS_ANNUEL_2024,
        "pass_mensuel_2024": PASS_MENSUEL_2024,
        "css_gratuite": bareme_css.gratuite,
        "css_participation": bareme_css.participation,
        "css_participation_montants": {
            "moins_de_60": {"par_personne": 365, "plafond_familial": 550},
            "plus_de_60": {"par_personne": 730, "plafond_familial": 1100},
        },
        "ame_seuil_mensuel_par_personne": round(bareme_ame.seuil_mensuel_par_personne, 2),
        "ame_majoration_par_personne_sup": round(bareme_ame.majoration_par_personne_sup, 2),
        "puma_seuil_exoneration_cotisation": round(bareme_puma.seuil_exoneration_cotisation, 2),
    }


@app.post("/api/validation-fiscale", response_model=ValidationFiscaleResponse, tags=["Validation"])
async def validation_fiscale(donnees: DonneesFiscalesInput):
    """Valide des données extraites d'un avis d'imposition."""
    donnees_dict = _donnees_to_dict(donnees)
    resultat = valider_extraction_fiscale(donnees_dict)
    return ValidationFiscaleResponse(
        valide=resultat["valide"],
        donnees=resultat["donnees"],
        erreur_code=resultat["erreur_code"],
        messages_erreur=resultat["messages_erreur"],
    )


@app.post("/api/eligibilite", response_model=EligibiliteResponse, tags=["Éligibilité"])
async def evaluer_eligibilite(req: EligibiliteRequest):
    """
    Pipeline complet d'éligibilité (stateless one-shot).
    N'utilise PAS de session — évaluation à la volée.
    """
    # Validation fiscale
    donnees_dict = _donnees_to_dict(req.donnees_fiscales)
    resultat_fiscal = valider_extraction_fiscale(donnees_dict)
    if not resultat_fiscal["valide"]:
        return EligibiliteResponse(
            succes=False,
            erreurs=resultat_fiscal["messages_erreur"],
            timestamp=_now(),
        )

    # Évaluation (stateless, pas de persistance)
    dossier = _build_dossier(req)
    _engine.evaluer(dossier)
    parcours = _agent_orientation.orienter(dossier)

    return EligibiliteResponse(
        succes=True,
        dossier=_to_dossier_schema(dossier),
        parcours=ParcoursSchema(
            aide_prioritaire=parcours["aide_prioritaire"],
            parcours=parcours["parcours"],
            recommandations=parcours["recommandations"],
            aides_secondaires=parcours["aides_secondaires"],
        ),
        timestamp=_now(),
    )


@app.post("/api/eligibilite/css", response_model=EligibiliteResponse, tags=["Éligibilité"])
async def evaluer_css_seul(req: EligibiliteRequest):
    """Évalue uniquement l'éligibilité CSS."""
    donnees_dict = _donnees_to_dict(req.donnees_fiscales)
    resultat_fiscal = valider_extraction_fiscale(donnees_dict)
    if not resultat_fiscal["valide"]:
        return EligibiliteResponse(
            succes=False, erreurs=resultat_fiscal["messages_erreur"], timestamp=_now()
        )

    dossier = _build_dossier(req)
    css_result = _engine.evaluer_css(dossier)
    dossier.aides = [css_result]
    _engine._generer_recommandations(dossier)

    return EligibiliteResponse(
        succes=True,
        dossier=_to_dossier_schema(dossier),
        timestamp=_now(),
    )


@app.post("/api/orientation", response_model=ParcoursSchema, tags=["Orientation"])
async def generer_orientation(req: EligibiliteRequest):
    """Génère un parcours de soins personnalisé."""
    donnees_dict = _donnees_to_dict(req.donnees_fiscales)
    resultat_fiscal = valider_extraction_fiscale(donnees_dict)
    if not resultat_fiscal["valide"]:
        raise HTTPException(status_code=422, detail=resultat_fiscal["messages_erreur"])

    dossier = _build_dossier(req)
    _engine.evaluer(dossier)
    parcours = _agent_orientation.orienter(dossier)

    return ParcoursSchema(
        aide_prioritaire=parcours["aide_prioritaire"],
        parcours=parcours["parcours"],
        recommandations=parcours["recommandations"],
        aides_secondaires=parcours["aides_secondaires"],
    )


# ──────────────────────────────────────────────
# SESSIONS (stateful via store, stateless via instance)
# ──────────────────────────────────────────────

@app.post("/api/session", response_model=SessionResponse, tags=["Conversation"])
async def creer_session(req: SessionRequest):
    """
    Crée une session persistée dans le store.
    
    Le session_id peut être:
    - Fourni par le client (ex: numéro WhatsApp, user_id)
    - Auto-généré si omis
    
    La session survit entre les requêtes et est isolée des autres utilisateurs.
    """
    # Validation fiscale
    donnees_dict = _donnees_to_dict(req.donnees_fiscales)
    resultat_fiscal = valider_extraction_fiscale(donnees_dict)
    if not resultat_fiscal["valide"]:
        raise HTTPException(status_code=422, detail=resultat_fiscal["messages_erreur"])

    # Session ID: fourni ou auto-généré
    session_id = req.session_id or str(uuid.uuid4())

    # Évaluation
    ctx = req.contexte
    dossier = DossierSante(
        rfr=req.donnees_fiscales.revenu_fiscal_de_reference,
        nombre_parts=req.donnees_fiscales.nombre_de_parts_fiscales,
        situation_famille=req.donnees_fiscales.situation_du_foyer,
        annee_revenus=req.donnees_fiscales.annee_des_revenus,
        age_beneficiaire=ctx.age_beneficiaire,
        nb_beneficiaires_foyer=ctx.nb_beneficiaires_foyer,
        situation_reguliere=ctx.situation_reguliere,
        residence_stable=ctx.residence_stable,
        dept_residence=ctx.dept_residence,
    )
    _engine.evaluer(dossier)

    # Persistance dans le store (isolé par session_id)
    _state_store.save(session_id, dossier)

    # Intro
    intro = (
        f"Bonjour 👋 J'ai analysé votre dossier.\n"
        f"RFR: {dossier.rfr}€ — Parts: {dossier.nombre_parts}\n\n"
    )
    for rec in dossier.recommendations:
        intro += f"{rec}\n"
    intro += "\nPosez-moi vos questions sur les aides, les documents, les démarches..."

    return SessionResponse(session_id=session_id, intro=intro, timestamp=_now())


@app.post("/api/conversation", response_model=ConversationResponse, tags=["Conversation"])
async def conversation(req: ConversationRequest):
    """
    Pose une question à l'agent conversation.

    Modes:
    - Avec session_id: charge le dossier depuis le store (stateful, isolé)
    - Sans session_id + donnees_fiscales: évaluation à la volée (stateless)
    - Sans rien: mode FAQ général
    """
    # Mode session (stateful via store)
    if req.session_id:
        if not _state_store.exists(req.session_id):
            raise HTTPException(status_code=404, detail="Session introuvable ou expirée.")
        reponse = _orchestrator.recevoir_message(req.session_id, req.message)
        return ConversationResponse(reponse=reponse, session_id=req.session_id, timestamp=_now())

    # Mode stateless (évaluation à la volée)
    if req.donnees_fiscales:
        donnees_dict = _donnees_to_dict(req.donnees_fiscales)
        resultat_fiscal = valider_extraction_fiscale(donnees_dict)
        if not resultat_fiscal["valide"]:
            raise HTTPException(status_code=422, detail=resultat_fiscal["messages_erreur"])

        ctx = req.contexte or ContexteUtilisateur()
        dossier = DossierSante(
            rfr=req.donnees_fiscales.revenu_fiscal_de_reference,
            nombre_parts=req.donnees_fiscales.nombre_de_parts_fiscales,
            situation_famille=req.donnees_fiscales.situation_du_foyer,
            annee_revenus=req.donnees_fiscales.annee_des_revenus,
            age_beneficiaire=ctx.age_beneficiaire,
            nb_beneficiaires_foyer=ctx.nb_beneficiaires_foyer,
            situation_reguliere=ctx.situation_reguliere,
            residence_stable=ctx.residence_stable,
        )
        _engine.evaluer(dossier)
        conv = AgentConversation(mode="local")
        reponse = conv.repondre(req.message, dossier)
        return ConversationResponse(reponse=reponse, timestamp=_now())

    # Mode FAQ
    conv = AgentConversation(mode="local")
    reponse = conv.repondre(req.message)
    return ConversationResponse(reponse=reponse, timestamp=_now())


@app.delete("/api/session/{session_id}", tags=["Conversation"])
async def supprimer_session(session_id: str):
    """Supprime une session du store."""
    if _state_store.delete(session_id):
        return {"status": "deleted", "session_id": session_id}
    raise HTTPException(status_code=404, detail="Session introuvable.")


# ──────────────────────────────────────────────
# CLI: choix du store au démarrage
# ──────────────────────────────────────────────

def _parse_args():
    parser = argparse.ArgumentParser(description="API d'Orientation Santé")
    parser.add_argument("--store", choices=["memory", "sqlite", "redis"],
                        default="memory", help="Type de store de persistance")
    parser.add_argument("--db-path", default=":memory:", help="Chemin DB SQLite")
    parser.add_argument("--redis-host", default="localhost", help="Host Redis")
    parser.add_argument("--redis-port", type=int, default=6379, help="Port Redis")
    parser.add_argument("--port", type=int, default=8000, help="Port API")
    parser.add_argument("--host", default="0.0.0.0", help="Host API")
    return parser.parse_args()


if __name__ == "__main__":
    import uvicorn

    args = _parse_args()

    # Configuration du store
    if args.store == "memory":
        store = create_store("memory")
    elif args.store == "sqlite":
        store = create_store("sqlite", db_path=args.db_path)
    elif args.store == "redis":
        store = create_store("redis", host=args.redis_host, port=args.redis_port)
    else:
        store = create_store("memory")

    configure(store)

    print(f"📦 Store: {type(store).__name__}")
    print(f"🌐 API: http://{args.host}:{args.port}")
    print(f"📚 Docs: http://{args.host}:{args.port}/docs")

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")