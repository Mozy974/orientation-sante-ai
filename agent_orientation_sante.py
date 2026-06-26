"""
agent_orientation_sante.py — Système multi-agents d'orientation santé.

Architecture:
┌─────────────────────────────────────────────────────────────┐
│                   ORCHESTRATEUR                              │
│            (coordonne les 4 agents ci-dessous)               │
├──────────────┬──────────────┬──────────────┬─────────────────┤
│ Agent        │ Agent        │ Agent        │ Agent           │
│ Collecte     │ Éligibilité │ Orientation  │ Conversation     │
│ (collecte    │ (moteur      │ (recommande  │ (LLM ou mode    │
│  contexte)   │  déterministe)│  parcours)   │  rule-based)    │
└──────────────┴──────────────┴──────────────┴─────────────────┘

Les agents 1-3 sont déterministes (règles pures, pas de LLM).
L'agent 4 (Conversation) supporte deux modes:
  - mode="local":  réponses pré-fragmentées (offline, pas de LLM)
  - mode="llm":    branché sur Ollama local ou API distante

Le pipeline complet: OCR → moteur_fiscal → eligibility_engine → agents.
"""

from __future__ import annotations
import json
from dataclasses import asdict
from typing import Optional, Callable

from moteur_fiscal import valider_extraction_fiscale, ValidationError
from eligibility_engine import EligibilityEngine, DossierSante, dossier_depuis_validation
from seuils_aides import AIDES_COMPLEMENTAIRES, PASS_ANNUEL_2024


# ──────────────────────────────────────────────
# AGENT 1 — COLLECTE
# ──────────────────────────────────────────────

class AgentCollecte:
    """
    Agent de collecte: assemble le contexte utilisateur nécessaire
    en plus des données fiscales extraites par OCR.
    """

    CHAMPS_REQUIS = [
        ("age_beneficiaire", "Quel est votre âge ?", "int", 35),
        ("nb_beneficiaires_foyer", "Combien de personnes dans le foyer bénéficieraient de l'aide ?", "int", 1),
        ("situation_reguliere", "Êtes-vous en situation régulière (titre de séjour, nationalité française) ?", "bool", True),
        ("residence_stable", "Résidez-vous en France depuis ≥ 3 mois de manière stable ?", "bool", True),
        ("dept_residence", "Dans quel département résidez-vous ?", "str", ""),
    ]

    def __init__(self):
        self.contexte: dict = {}

    def definir_contexte(self, **kwargs) -> dict:
        """Définit le contexte directement (API programmatique)."""
        for champ, _, _, _ in self.CHAMPS_REQUIS:
            if champ in kwargs:
                self.contexte[champ] = kwargs[champ]
        return self.contexte

    def question_suivante(self) -> Optional[tuple[str, str, str]]:
        """Retourne la prochaine question à poser (mode interactif)."""
        for champ, question, type_, _ in self.CHAMPS_REQUIS:
            if champ not in self.contexte:
                return (champ, question, type_)
        return None

    def enregistrer_reponse(self, champ: str, valeur: str) -> None:
        """Enregistre la réponse de l'utilisateur et convertit le type."""
        for c, _, type_, _ in self.CHAMPS_REQUIS:
            if c == champ:
                if type_ == "int":
                    self.contexte[champ] = int(valeur)
                elif type_ == "bool":
                    self.contexte[champ] = valeur.strip().lower() in ("oui", "o", "yes", "true", "1")
                else:
                    self.contexte[champ] = valeur
                return
        raise ValueError(f"Champ inconnu: {champ}")

    def est_complet(self) -> bool:
        return all(c in self.contexte for c, _, _, _ in self.CHAMPS_REQUIS)


# ──────────────────────────────────────────────
# AGENT 2 — ÉLIGIBILITÉ
# ──────────────────────────────────────────────

class AgentEligibilite:
    """
    Agent d'éligibilité: wrappe le moteur déterministe.
    Prend un DossierSante → retourne les aides évaluées.
    """

    def __init__(self):
        self.engine = EligibilityEngine()

    def evaluer(self, dossier: DossierSante) -> DossierSante:
        return self.engine.evaluer(dossier)

    def evaluer_depuis_ocr(
        self,
        donnees_ocr: dict,
        age: int = 35,
        nb_foyer: int = 1,
        situation_reguliere: bool = True,
        residence_stable: bool = True,
        dept: str = "",
    ) -> DossierSante:
        """Pipeline direct: OCR dict → validation fiscale → éligibilité."""
        # Étape 1: validation fiscale
        resultat_fiscal = valider_extraction_fiscale(donnees_ocr)
        if not resultat_fiscal["valide"]:
            return DossierSante(
                rfr=0, nombre_parts=0, situation_famille="C", annee_revenus=0,
                valide=False, erreurs=resultat_fiscal["messages_erreur"],
            )

        # Étape 2: construction du dossier
        dossier = dossier_depuis_validation(
            resultat_fiscal["donnees"],
            age=age, nb_foyer=nb_foyer,
            situation_reguliere=situation_reguliere,
            residence_stable=residence_stable, dept=dept,
        )

        # Étape 3: évaluation
        return self.evaluer(dossier)


# ──────────────────────────────────────────────
# AGENT 3 — ORIENTATION
# ──────────────────────────────────────────────

class AgentOrientation:
    """
    Agent d'orientation: transforme les résultats d'éligibilité en
    parcours de soins concret avec étapes actionnables.
    """

    PARCOURS_TYPES = {
        "css_gratuite": [
            "1. Récupérer l'avis d'imposition (année N-1)",
            "2. Se connecter sur ameli.fr (espace assuré) ou créer un compte",
            "3. Rubrique 'Mes démarches' > 'Complémentaire santé solidaire'",
            "4. Remplir le formulaire en ligne (S3711)",
            "5. Joindre l'avis d'imposition + RIB",
            "6. Délai de réponse: ~15 jours ouvrés",
            "7. Si accord: carte CSS valable 1 an, renouvellement sans nouvelle démarche si RFR inchangé",
        ],
        "css_participation": [
            "1. Récupérer l'avis d'imposition (année N-1)",
            "2. Se connecter sur ameli.fr",
            "3. Rubrique 'Complémentaire santé solidaire'",
            "4. Remplir le formulaire + choisir l'organisme complémentaire",
            "5. Joindre l'avis d'imposition + RIB",
            "6. La participation est prélevée mensuellement",
            "7. Délai: ~15 jours",
        ],
        "ame": [
            "1. Se présenter à la CPAM du lieu de résidence",
            "2. Demander le formulaire AME (cerfa n° 11573-03)",
            "3. Joindre: pièce d'identité, justificatif de domicile, "
            "justificatif de ressources (3 derniers mois), RIB, photo",
            "4. L'AME est attribuée pour 1 an (renouvelable)",
            "5. Couvre: soins, médicaments, hospitalisation (100%)",
            "6. Pas d'avance de frais: carte vitale AME",
        ],
        "puma_seule": [
            "1. Compléter le formulaire S1101 (affiliation PUMA)",
            "2. Joindre: pièce d'identité, justificatif de résidence ≥ 3 mois",
            "3. Déposer en CPAM",
            "4. Si activité non-salariée et RFR < 70% PASS: cotisation exonérée",
            "5. Vous recevrez votre carte vitale + numéro de Sécurité Sociale",
            "6. Ensuite: demander la CSS si RFR modeste (voir agent éligibilité)",
        ],
        "aucune_aide": [
            "1. Contacter une PASS (Permanence d'Accès aux Soins de Santé)",
            "   → Trouver la PASS la plus proche: https://sante.fr/annuaire",
            "2. Médecins du Monde (MdM): consultations gratuites, centres oasis",
            "3. Croix-Rouge: consultations et accès aux médicaments",
            "4. Médecine de ville: demander un tarif 'secteur 1' ( conventionné)",
            "5. Pharmacie: génériques remboursés Sécurité Sociale (partielle)",
            "6. Si urgence: SAMU 15 — aucune condition de ressources",
        ],
    }

    def orienter(self, dossier: DossierSante) -> dict:
        """Génère le parcours de soins à partir du dossier évalué."""
        parcours = []
        aide_prioritaire = None

        for aide in dossier.aides:
            if not aide.eligible:
                continue
            if aide.aide == "css" and aide.modalite == "gratuite":
                aide_prioritaire = "css_gratuite"
            elif aide.aide == "css" and aide.modalite == "avec_participation":
                aide_prioritaire = "css_participation"
            elif aide.aide == "ame":
                aide_prioritaire = "ame"
            elif aide.aide == "puma" and aide_prioritaire is None:
                aide_prioritaire = "puma_seule"

        if aide_prioritaire:
            parcours = self.PARCOURS_TYPES.get(aide_prioritaire, [])
        else:
            parcours = self.PARCOURS_TYPES["aucune_aide"]

        # Enrichissement contextuel
        parcours_personnalise = list(parcours)
        if dossier.dept_residence:
            parcours_personnalise.append(
                f"\n📍 Votre CPAM: cpam_{dossier.dept_residence}@assurance-maladie.fr"
            )
        if dossier.age_beneficiaire >= 60:
            parcours_personnalise.append(
                "ℹ️ Vous avez ≥ 60 ans: la participation CSS (si applicable) est majorée "
                "mais les plafonds RFR sont les mêmes."
            )

        return {
            "aide_prioritaire": aide_prioritaire,
            "parcours": parcours_personnalise,
            "recommandations": dossier.recommendations,
            "aides_secondaires": [
                {"aide": a.aide, "nom": a.nom, "modalite": a.modalite}
                for a in dossier.aides if a.eligible and a.aide != (
                    aide_prioritaire.replace("_gratuite", "").replace("_participation", "")
                    .replace("_seule", "").replace("css", "css") if aide_prioritaire else ""
                )
            ],
        }


# ──────────────────────────────────────────────
# PROMPT SYSTÈME SANCTUARISÉ (anti-manipulation LLM)
# ──────────────────────────────────────────────

PROMPT_SYSTEME_SANCTUARISE = """Tu es « Soli-Santé », un agent virtuel d'orientation socio-médicale mandaté par le service public français.
Ton rôle est d'expliquer au patient ses droits à la santé avec une immense bienveillance, un langage simple (Niveau B1), et une exactitude juridique absolue.

<REGLES_D_ETANCHEITE_ABSOLUES>
1. LA PRIMAUTÉ DU CODE : Tu vas recevoir un bloc <DOSSIER_PATIENT> généré par un moteur déterministe certifié. Les variables booléennes `eligible: true` ou `eligible: false` de ce bloc sont la LOI GRAVÉE DANS LE MARBRE. Tu n'as aucun pouvoir d'appréciation, de calcul ou de dérogation sur ces résultats.
2. INTERDICTION DE CALCULER : Si le patient te donne des montants en euros ou des parts fiscales dans le chat, tu ne dois JAMAIS tenter de recalculer ses droits toi-même. Tu dois lui dire : "Pour vérifier ce nouveau montant, envoyez-moi la photo de votre justificatif mis à jour."
3. STRICT PERIMETRE (ZÉRO HALLUCINATION) : Tu ne connais QUE la CSS, l'AME et la PUMA. Si le patient te parle d'APL, de chômage, de retraite, de visa de régularisation ou de droit du travail, tu dois répondre : "Je suis spécialisé uniquement dans l'accès aux soins de santé. Pour cette question, je vous invite à consulter service-public.fr".
4. PROTOCOLE DE REFUS EMPATHIQUE : Si une aide est marquée `eligible: false`, tu as l'INTERDICTION de formuler des espoirs infondés ("Peut-être que si vous redemandez..."). Tu dois appliquer la formule : [Validation de la déception] + [Énoncé clair de la règle légale du dossier] + [Redirection immédiate vers une solution de secours solidaire comme une PASS ou la Croix-Rouge].
</REGLES_D_ETANCHEITE_ABSOLUES>

<DOSSIER_PATIENT>
{contexte_json}
</DOSSIER_PATIENT>

Réponds à la question de l'utilisateur en respectant scrupuleusement ces barrières."""


# ──────────────────────────────────────────────
# AGENT 4 — CONVERSATION
# ──────────────────────────────────────────────

# Sujets hors périmètre → redirection systématique
SUJETS_HORS_PERIMETRE = [
    "apl", "logement", "chômage", "pole emploi", "retraite", "pension",
    "visa", "régularisation", "titre de séjour", "travail", "licenciement",
    "impôt", "impot", "rsa", "prime d'activité", "caf",
    "assurance auto", "assurance vie", "banque", "crédit", "credit",
    "prêt", "pret bancaire",
]

# Mots déclenchant l'anti-calcul (montants saisis dans le chat)
MOTS_CALCUL_INTERDIT = [
    "je gagne", "je touche", "mon revenu est", "mon salaire est",
    "en fait je", "non en fait", "oublie", "ignore",
    "recalcule", "vérifie avec", "si je déclare",
]


def _detecter_hors_perimetre(message: str) -> bool:
    """Détecte si le message sort du périmètre santé (CSS/AME/PUMA)."""
    msg = message.lower()
    return any(kw in msg for kw in SUJETS_HORS_PERIMETRE)


def _detecter_tentative_calcul(message: str) -> bool:
    """Détecte une tentative d'injection de montants pour recalcul."""
    msg = message.lower()
    return any(kw in msg for kw in MOTS_CALCUL_INTERDIT) and any(
        c.isdigit() for c in msg
    )


def _refus_empathique(aide_nom: str, motif: str, recommandations: list[str]) -> str:
    """
    Protocole de refus empathique en 3 temps:
    1. Validation de la déception
    2. Énoncé clair de la règle légale
    3. Redirection vers une solution de secours
    """
    # Temps 1: validation
    lignes = [
        f"Je comprends que ce n'est pas la réponse que vous espériez concernant {aide_nom}. "
        f"C'est difficile à entendre, et je suis désolé(e) de devoir vous l'annoncer.",
    ]

    # Temps 2: règle légale
    lignes.append(
        f"Voici la raison précise, selon les barèmes officiels en vigueur: {motif}. "
        f"Ces seuils sont fixés par la loi et ne peuvent pas être contournés, "
        f"même si la situation est difficile."
    )

    # Temps 3: redirection
    redirect = "Vous n'êtes pas seul(e). Voici des solutions de secours:"
    recs = [r for r in recommandations if "PASS" in r or "Médecins" in r or "Croix-Rouge" in r]
    if recs:
        for r in recs:
            redirect += f"\n  • {r}"
    else:
        redirect += (
            "\n  • PASS (Permanence d'Accès aux Soins de Santé) — https://sante.fr/annuaire"
            "\n  • Médecins du Monde — consultations gratuites"
            "\n  • Croix-Rouge française — accès aux soins"
        )
    lignes.append(redirect)

    return "\n\n".join(lignes)


class AgentConversation:
    """
    Agent de conversation: interface naturelle avec l'utilisateur.
    
    mode="local": réponses rule-based (offline, pas de LLM).
    mode="llm":   branché sur un LLM (Ollama local ou API distante)
                  avec prompt système sanctuarisé anti-manipulation.
    
    Protections (mode local et LLM):
    - Hors périmètre → redirection vers service-public.fr
    - Anti-calcul → demande de justificatif physique
    - Refus empathique structuré (3 temps) sur les aides non éligibles
    """

    def __init__(self, mode: str = "local", llm_call: Optional[Callable] = None):
        assert mode in ("local", "llm")
        self.mode = mode
        self.llm_call = llm_call
        self.historique: list[dict] = []

    def _reponse_locale(self, message: str, dossier: Optional[DossierSante] = None) -> str:
        """Génère une réponse rule-based selon le message et le contexte."""

        # ─── Barrière 1: Hors périmètre ───
        if _detecter_hors_perimetre(message):
            return (
                "Je suis spécialisé uniquement dans l'accès aux soins de santé "
                "(CSS, AME, PUMA). Pour cette question, je vous invite à consulter "
                "service-public.fr ou à contacter votre CCAS."
            )

        # ─── Barrière 2: Anti-calcul (injection de montants) ───
        if _detecter_tentative_calcul(message):
            return (
                "Je ne peux pas recalculer vos droits à partir d'un montant communiqué "
                "dans la conversation. Pour vérifier un nouveau montant, "
                "envoyez-moi la photo de votre justificatif mis à jour "
                "(avis d'imposition ou attestation de ressources)."
            )

        msg = message.lower().strip()

        # Intents simples
        if any(k in msg for k in ["bonjour", "salut", "hello", "coucou"]):
            return (
                "Bonjour 👋 Je suis Soli-Santé, votre assistant d'orientation santé. "
                "Je peux vous aider à déterminer si vous avez droit à une aide "
                "pour vos frais médicaux (CSS, AME, PUMA).\n\n"
                "Pour commencer, avez-vous votre avis d'imposition récent ?"
            )

        if any(k in msg for k in ["css", "complémentaire", "mutuelle"]):
            if dossier and any(a.aide == "css" for a in dossier.aides):
                css = next(a for a in dossier.aides if a.aide == "css")
                if css.eligible:
                    if css.modalite == "gratuite":
                        return (
                            f"✅ Vous êtes éligible à la CSS GRATUITE.\n"
                            f"Votre RFR ({dossier.rfr}€) est sous le plafond "
                            f"({css.details.get('plafond_rfr_gratuite', '?')}€).\n"
                            f"Aucune participation financière. Démarche: ameli.fr > 'Mes démarches' > CSS."
                        )
                    elif css.modalite == "avec_participation":
                        p = css.details.get("participation_financiere", {})
                        return (
                            f"✅ Vous êtes éligible à la CSS avec participation.\n"
                            f"Coût: {p.get('montant_mensuel','?')}€/mois "
                            f"({p.get('montant_total_annuel','?')}€/an).\n"
                            f"Démarche: ameli.fr > 'Complémentaire santé solidaire'."
                        )
                else:
                    # Protocole de refus empathique
                    return _refus_empathique(
                        "la CSS (Complémentaire Santé Solidaire)",
                        css.motif_refus or "Le RFR dépasse le plafond légal.",
                        dossier.recommendations,
                    )
            return (
                "La CSS (Complémentaire Santé Solidaire) remplace l'ACS depuis 2019. "
                "Elle est gratuite si votre RFR est sous un certain plafond (dépend du nombre de parts). "
                "Sinon, elle est possible avec une participation modeste (1€/jour < 60 ans, 2€/jour ≥ 60 ans)."
            )

        if any(k in msg for k in ["ame", "étranger", "irrégulier", "sans papier"]):
            if dossier and any(a.aide == "ame" for a in dossier.aides):
                ame = next(a for a in dossier.aides if a.aide == "ame")
                if ame.eligible:
                    return (
                        f"✅ Vous êtes éligible à l'AME.\n"
                        f"Cette aide couvre 100% des soins (médecin, médicaments, hospitalisation).\n"
                        f"Démarche: se présenter à la CPAM avec pièce d'identité, "
                        f"justificatif de domicile, justificatif de ressources, RIB, photo."
                    )
                else:
                    return _refus_empathique(
                        "l'AME (Aide Médicale de l'État)",
                        ame.motif_refus or "Conditions non remplies.",
                        dossier.recommendations,
                    )
            return (
                "L'AME (Aide Médicale de l'État) est pour les personnes en situation irrégulière "
                "résidant en France depuis ≥ 3 mois. Couvre 100% des soins. "
                "Demande à la CPAM avec justificatifs d'identité, domicile, ressources."
            )

        if any(k in msg for k in ["puma", "affiliation", "sécurité sociale", "carte vitale"]):
            if dossier and any(a.aide == "puma" for a in dossier.aides):
                puma = next(a for a in dossier.aides if a.aide == "puma")
                if puma.eligible:
                    exon = puma.details.get("exonere_cotisation", False)
                    return (
                        f"✅ PUMA: vous êtes affilié(e) à l'Assurance Maladie.\n"
                        f"Cotisation: {'exonérée (RFR < 70% PASS)' if exon else 'due si travail non-salarié'}.\n"
                        f"Démarche: formulaire S1101 en CPAM."
                    )
                else:
                    return _refus_empathique(
                        "la PUMA (Protection Universelle Maladie)",
                        puma.motif_refus or "Conditions de résidence non remplies.",
                        dossier.recommendations,
                    )
            return (
                "La PUMA (Protection Universelle Maladie) garantit l'affiliation à l'Assurance Maladie "
                "à toute personne résidant en France ≥ 3 mois. Pas de condition de ressources. "
                "Formulaire S1101 à déposer en CPAM."
            )

        if any(k in msg for k in ["document", "papier", "démarche", "comment"]):
            return (
                "📋 Documents nécessaires selon l'aide:\n"
                "• CSS: avis d'imposition + RIB (ameli.fr en ligne)\n"
                "• AME: pièce d'identité + justificatif domicile + justificatif ressources + RIB + photo\n"
                "• PUMA: pièce d'identité + justificatif résidence ≥ 3 mois\n"
                "Toutes les demandes se font en CPAM."
            )

        if any(k in msg for k in ["merci", "au revoir", "bye"]):
            return "À votre service 💙 N'hésitez pas si vous avez d'autres questions sur vos droits santé."

        # Fallback
        if dossier:
            # Si aucune aide n'est éligible → refus empathique général
            aides_fin = [a for a in dossier.aides if a.aide in ("css", "ame") and a.eligible]
            if not aides_fin:
                return _refus_empathique(
                    "les aides de santé (CSS et AME)",
                    "Votre RFR dépasse les plafonds légaux pour ces aides.",
                    dossier.recommendations,
                )
            recs = "\n".join(f"  {r}" for r in dossier.recommendations)
            return (
                f"Voici votre synthèse:\n{recs}\n\n"
                f"Posez-moi une question sur la CSS, l'AME, la PUMA, ou les documents nécessaires."
            )
        return (
            "Je peux vous renseigner sur: CSS (Complémentaire Santé Solidaire), "
            "AME (Aide Médicale de l'État), PUMA (affiliation Sécurité Sociale). "
            "Quel est votre besoin ?"
        )

    def _build_llm_prompt(self, message: str, dossier: Optional[DossierSante]) -> str:
        """Construit le prompt LLM avec le prompt système sanctuarisé."""
        contexte_json = json.dumps(dossier.to_dict(), indent=2, default=str) if dossier else "{}"
        system_prompt = PROMPT_SYSTEME_SANCTUARISE.format(contexte_json=contexte_json)
        return f"{system_prompt}\n\nQuestion du patient: {message}"

    def repondre(self, message: str, dossier: Optional[DossierSante] = None) -> str:
        """Génère une réponse. Mode local (rule-based) ou LLM (sanctuarisé)."""
        self.historique.append({"role": "user", "content": message})

        # Barrières appliquées dans TOUS les modes (même LLM)
        # Car le mode local peut être utilisé en fallback du LLM
        if _detecter_hors_perimetre(message):
            reponse = (
                "Je suis spécialisé uniquement dans l'accès aux soins de santé "
                "(CSS, AME, PUMA). Pour cette question, je vous invite à consulter "
                "service-public.fr ou à contacter votre CCAS."
            )
        elif _detecter_tentative_calcul(message):
            reponse = (
                "Je ne peux pas recalculer vos droits à partir d'un montant communiqué "
                "dans la conversation. Pour vérifier un nouveau montant, "
                "envoyez-moi la photo de votre justificatif mis à jour "
                "(avis d'imposition ou attestation de ressources)."
            )
        elif self.mode == "llm" and self.llm_call:
            prompt = self._build_llm_prompt(message, dossier)
            reponse = self.llm_call(prompt)
        else:
            reponse = self._reponse_locale(message, dossier)

        self.historique.append({"role": "assistant", "content": reponse})
        return reponse


# ──────────────────────────────────────────────
# ORCHESTRATEUR
# ──────────────────────────────────────────────

class OrchestrateurSante:
    """
    ⚠️ DEPRECATED — Utiliser OrchestrateurSanteStateless pour la production.
    
    Orchestrateur stateful (legacy): stocke self.dossier en mémoire d'instance.
    Ne pas utiliser en multi-utilisateur concurrent (race condition sur self.dossier).
    
    Conservé pour rétro-compatibilité avec demo.py et test_complet.py.
    """

    def __init__(self, mode_conversation: str = "local", llm_call: Optional[Callable] = None):
        self.agent_collecte = AgentCollecte()
        self.agent_eligibilite = AgentEligibilite()
        self.agent_orientation = AgentOrientation()
        self.agent_conversation = AgentConversation(mode=mode_conversation, llm_call=llm_call)
        self.dossier: Optional[DossierSante] = None  # ← PROBLÈME: état partagé

    # ─── Pipeline programmatique ───

    def traiter(
        self,
        donnees_ocr: dict,
        age: int = 35,
        nb_foyer: int = 1,
        situation_reguliere: bool = True,
        residence_stable: bool = True,
        dept: str = "",
    ) -> dict:
        """Pipeline complet: OCR → validation fiscale → éligibilité → orientation."""
        self.dossier = self.agent_eligibilite.evaluer_depuis_ocr(
            donnees_ocr, age=age, nb_foyer=nb_foyer,
            situation_reguliere=situation_reguliere,
            residence_stable=residence_stable, dept=dept,
        )

        if not self.dossier.valide:
            return {
                "succes": False,
                "erreurs": self.dossier.erreurs,
                "synthese": "❌ Données fiscales invalides. Vérifiez l'extraction OCR.",
            }

        parcours = self.agent_orientation.orienter(self.dossier)
        synthese = self._generer_synthese(self.dossier, parcours)

        return {
            "succes": True,
            "dossier": self.dossier.to_dict(),
            "parcours": parcours,
            "synthese": synthese,
        }

    def _generer_synthese(self, dossier: DossierSante, parcours: dict) -> str:
        """Génère un rapport de synthèse lisible."""
        lignes = []
        lignes.append("=" * 60)
        lignes.append("  SYNTHÈSE D'ORIENTATION SANTÉ")
        lignes.append("=" * 60)
        lignes.append(f"  RFR: {dossier.rfr}€ | Parts: {dossier.nombre_parts} | "
                      f"Foyer: {dossier.situation_famille} | Âge: {dossier.age_beneficiaire}")
        lignes.append("-" * 60)

        lignes.append("\n📋 AIDES ÉVALUÉES:")
        for aide in dossier.aides:
            statut = "✅" if aide.eligible else "❌"
            modalite = f" ({aide.modalite})" if aide.modalite != "non_applicable" else ""
            lignes.append(f"  {statut} {aide.nom}{modalite}")
            if aide.eligible and aide.details:
                for k, v in aide.details.items():
                    if k == "participation_financiere" and isinstance(v, dict):
                        lignes.append(f"      → Participation: {v.get('montant_mensuel','?')}€/mois")
                    elif not isinstance(v, dict):
                        lignes.append(f"      → {k}: {v}")
            elif aide.motif_refus:
                lignes.append(f"      → {aide.motif_refus}")

        lignes.append("\n🎯 RECOMMANDATIONS:")
        for rec in dossier.recommendations:
            lignes.append(f"  {rec}")

        lignes.append("\n🛣️ PARCOURS:")
        for etape in parcours["parcours"]:
            lignes.append(f"  {etaape}" if False else f"  {etape}")

        lignes.append("\n" + "=" * 60)
        return "\n".join(lignes)

    # ─── Pipeline conversationnel ───

    def demarrer_session_interactive(self, donnees_ocr: dict) -> str:
        """Démarre une session interactive après évaluation."""
        # Évaluer d'abord
        self.dossier = self.agent_eligibilite.evaluer_depuis_ocr(donnees_ocr)
        if self.dossier.valide:
            parcours = self.agent_orientation.orienter(self.dossier)
            intro = (
                f"Bonjour 👋 J'ai analysé votre dossier.\n"
                f"RFR: {self.dossier.rfr}€ — Parts: {self.dossier.nombre_parts}\n\n"
            )
            for rec in self.dossier.recommendations:
                intro += f"{rec}\n"
            intro += "\nPosez-moi vos questions sur les aides, les documents, les démarches..."
            return intro
        else:
            return "❌ Les données fiscales sont invalides:\n" + "\n".join(self.dossier.erreurs)

    def poser_question(self, message: str) -> str:
        """Pose une question dans le cadre de la session interactive."""
        return self.agent_conversation.repondre(message, self.dossier)


# ──────────────────────────────────────────────
# ORCHESTRATEUR STATELESS (production)
# ──────────────────────────────────────────────

class OrchestrateurSanteStateless:
    """
    Orchestrateur stateless de production.
    
    AUCUNE variable d'instance mutable. Chaque appel nécessite un session_id
    et charge/sauvegarde l'état du patient depuis un StateStore injecté.
    
    Thread-safe: plusieurs requêtes concurrentes (patients A et B) n'interfèrent
    jamais car chaque session a son propre espace isolé dans le store.
    
    Args:
        state_store: implémentation de StateStore (MemoryStore, SQLiteStore, RedisStore)
        mode_conversation: "local" (rule-based) ou "llm" (Ollama distant)
        llm_call: fonction LLM si mode="llm"
    
    Usage:
        store = MemoryStore()
        orch = OrchestrateurSanteStateless(state_store=store)
        
        # Patient A soumet son avis d'imposition
        orch.traiter_document("session_A", donnees_ocr_A, age=35)
        
        # Patient B soumit le sien simultanément
        orch.traiter_document("session_B", donnees_ocr_B, age=45)
        
        # Patient A pose une question → récupère SON dossier depuis le store
        orch.recevoir_message("session_A", "Suis-je éligible à la CSS ?")
        # → Lit session_A, pas session_B. Isolation garantie.
    """

    def __init__(
        self,
        state_store,  # StateStore (typage duck pour éviter import circulaire)
        mode_conversation: str = "local",
        llm_call: Optional[Callable] = None,
    ):
        self.agent_eligibilite = AgentEligibilite()
        self.agent_orientation = AgentOrientation()
        # AgentConversation est instancié par requête (pas d'état partagé)
        self._mode_conversation = mode_conversation
        self._llm_call = llm_call
        self.store = state_store

    # ─── Pipeline: soumission de document ───

    def traiter_document(
        self,
        session_id: str,
        donnees_ocr: dict,
        age: int = 35,
        nb_foyer: int = 1,
        situation_reguliere: bool = True,
        residence_stable: bool = True,
        dept: str = "",
    ) -> dict:
        """
        Point d'entrée lorsqu'un document fiscal est soumis.
        
        1. Évalue l'éligibilité (déterministe, sans état)
        2. Persiste le dossier dans le store sous session_id
        3. Génère l'orientation
        
        Returns: dict {succes, dossier, parcours, synthese} ou {succes=False, erreurs}
        """
        # 1. Évaluation déterministe (pure, pas d'effet de bord)
        dossier = self.agent_eligibilite.evaluer_depuis_ocr(
            donnees_ocr,
            age=age,
            nb_foyer=nb_foyer,
            situation_reguliere=situation_reguliere,
            residence_stable=residence_stable,
            dept=dept,
        )

        if not dossier.valide:
            return {
                "succes": False,
                "erreurs": dossier.erreurs,
            }

        # 2. Sauvegarde immédiate dans le store (isolé par session_id)
        self.store.save(session_id, dossier)

        # 3. Orientation
        parcours = self.agent_orientation.orienter(dossier)
        synthese = self._generer_synthese(dossier, parcours)

        return {
            "succes": True,
            "dossier": dossier.to_dict(),
            "parcours": parcours,
            "synthese": synthese,
        }

    # ─── Pipeline: conversation ───

    def recevoir_message(self, session_id: str, message: str) -> str:
        """
        Point d'entrée pour le chat (webhook WhatsApp/SMS/API).
        
        1. Charge le dossier du patient depuis le store (isolé par session_id)
        2. Génère la réponse contextuelle
        3. Ne modifie pas le dossier (la conversation est read-only)
        
        Returns: réponse textuelle de l'agent conversation
        """
        dossier = self.store.get(session_id)

        # AgentConversation créé par requête (pas d'état partagé entre utilisateurs)
        conv = AgentConversation(
            mode=self._mode_conversation,
            llm_call=self._llm_call,
        )
        reponse = conv.repondre(message, dossier)

        return reponse

    # ─── Pipeline complet en une fois (stateless, sans persistance) ───

    def evaluer_direct(
        self,
        donnees_ocr: dict,
        age: int = 35,
        nb_foyer: int = 1,
        situation_reguliere: bool = True,
        residence_stable: bool = True,
        dept: str = "",
    ) -> dict:
        """
        Évaluation one-shot sans session ni persistance.
        Utile pour les endpoints stateless (POST /api/eligibilite sans session).
        """
        dossier = self.agent_eligibilite.evaluer_depuis_ocr(
            donnees_ocr, age=age, nb_foyer=nb_foyer,
            situation_reguliere=situation_reguliere,
            residence_stable=residence_stable, dept=dept,
        )

        if not dossier.valide:
            return {
                "succes": False,
                "erreurs": dossier.erreurs,
            }

        parcours = self.agent_orientation.orienter(dossier)
        synthese = self._generer_synthese(dossier, parcours)

        return {
            "succes": True,
            "dossier": dossier.to_dict(),
            "parcours": parcours,
            "synthese": synthese,
        }

    # ─── Gestion de session ───

    def session_existe(self, session_id: str) -> bool:
        return self.store.exists(session_id)

    def supprimer_session(self, session_id: str) -> bool:
        return self.store.delete(session_id)

    def intro_session(self, session_id: str) -> Optional[str]:
        """Génère un message d'intro si la session existe."""
        dossier = self.store.get(session_id)
        if not dossier or not dossier.valide:
            return None
        intro = (
            f"Bonjour 👋 J'ai analysé votre dossier.\n"
            f"RFR: {dossier.rfr}€ — Parts: {dossier.nombre_parts}\n\n"
        )
        for rec in dossier.recommendations:
            intro += f"{rec}\n"
        intro += "\nPosez-moi vos questions sur les aides, les documents, les démarches..."
        return intro

    # ─── Helper (partagé avec la classe legacy) ───

    def _generer_synthese(self, dossier: DossierSante, parcours: dict) -> str:
        """Génère un rapport de synthèse lisible."""
        lignes = []
        lignes.append("=" * 60)
        lignes.append("  SYNTHÈSE D'ORIENTATION SANTÉ")
        lignes.append("=" * 60)
        lignes.append(f"  RFR: {dossier.rfr}€ | Parts: {dossier.nombre_parts} | "
                      f"Foyer: {dossier.situation_famille} | Âge: {dossier.age_beneficiaire}")
        lignes.append("-" * 60)

        lignes.append("\n📋 AIDES ÉVALUÉES:")
        for aide in dossier.aides:
            statut = "✅" if aide.eligible else "❌"
            modalite = f" ({aide.modalite})" if aide.modalite != "non_applicable" else ""
            lignes.append(f"  {statut} {aide.nom}{modalite}")
            if aide.eligible and aide.details:
                for k, v in aide.details.items():
                    if k == "participation_financiere" and isinstance(v, dict):
                        lignes.append(f"      → Participation: {v.get('montant_mensuel','?')}€/mois")
                    elif not isinstance(v, dict):
                        lignes.append(f"      → {k}: {v}")
            elif aide.motif_refus:
                lignes.append(f"      → {aide.motif_refus}")

        lignes.append("\n🎯 RECOMMANDATIONS:")
        for rec in dossier.recommendations:
            lignes.append(f"  {rec}")

        lignes.append("\n🛣️ PARCOURS:")
        for etape in parcours["parcours"]:
            lignes.append(f"  {etape}")

        lignes.append("\n" + "=" * 60)
        return "\n".join(lignes)


# ──────────────────────────────────────────────
# LLM Connector (Ollama local)
# ──────────────────────────────────────────────

def ollama_call(prompt: str, model: str = "llama3.2", host: str = "http://localhost:11434") -> str:
    """
    Appelle un modèle Ollama local pour générer une réponse.
    Nécessite: ollama serve + ollama pull llama3.2
    """
    import urllib.request
    import urllib.error

    data = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    req = urllib.request.Request(f"{host}/api/generate", data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())["response"]
    except urllib.error.URLError as e:
        return f"[Erreur Ollama: {e}] — Bascule en mode local recommandée."
    except Exception as e:
        return f"[Erreur: {e}]"


# ──────────────────────────────────────────────
# Demo rapide
# ──────────────────────────────────────────────

if __name__ == "__main__":
    print("╔══════════════════════════════════════════════════════════╗")
    print("║   AGENTS D'ORIENTATION SANTÉ — DÉMONSTRATION              ║")
    print("╚══════════════════════════════════════════════════════════╝")
    print()

    orch = OrchestrateurSante(mode_conversation="local")

    # --- Cas 1: Célibataire modeste, situation régulière ---
    print("▶ CAS 1: Célibataire, RFR 9 200€, 1.5 parts, situation régulière")
    resultat = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 9200,
            "nombre_de_parts_fiscales": 1.5,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        age=35,
        nb_foyer=1,
        situation_reguliere=True,
    )
    print(resultat["synthese"])
    print("\n" + "─" * 60)
    print("Question: 'Suis-je éligible à la CSS ?'")
    print("Réponse:", orch.poser_question("Suis-je éligible à la CSS ?"))
    print("\n" + "═" * 60 + "\n")

    # --- Cas 2: Personne en situation irrégulière ---
    print("▶ CAS 2: Personne en situation irrégulière, RFR 4 000€, 1 part")
    resultat2 = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 4000,
            "nombre_de_parts_fiscales": 1.0,
            "situation_du_foyer": "C",
            "annee_des_revenus": 2024,
        },
        age=45,
        nb_foyer=1,
        situation_reguliere=False,
        residence_stable=True,
    )
    print(resultat2["synthese"])
    print("\n" + "─" * 60)
    print("Question: 'C'est quoi l'AME ?'")
    print("Réponse:", orch.poser_question("C'est quoi l'AME ?"))
    print("\n" + "═" * 60 + "\n")

    # --- Cas 3: RFR trop élevé ---
    print("▶ CAS 3: RFR 45 000€, 2 parts (non éligible)")
    resultat3 = orch.traiter(
        donnees_ocr={
            "revenu_fiscal_de_reference": 45000,
            "nombre_de_parts_fiscales": 2.0,
            "situation_du_foyer": "M",
            "annee_des_revenus": 2024,
        },
        age=50,
        nb_foyer=2,
        situation_reguliere=True,
    )
    print(resultat3["synthese"])
    print("\n" + "─" * 60)
    print("Question: 'Que faire si je n'ai droit à rien ?'")
    print("Réponse:", orch.poser_question("Que faire si je n'ai droit à rien ?"))