from typing import Literal, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

class DocumentFiscalModel(BaseModel):
    """
    Modèle Pydantic strict pour la validation et le typage des données 
    extraites d'un avis d'imposition français.
    """
    # Utilisation d'alias pour matcher directement les libellés types des OCR
    rfr: int = Field(
        ..., 
        alias="revenu_fiscal_de_reference", 
        ge=0, 
        description="Revenu Fiscal de Référence (RFR) en euros."
    )
    nombre_parts: float = Field(
        ..., 
        alias="nombre_de_parts_fiscales", 
        gt=0, 
        description="Nombre de parts de quotient familial."
    )
    situation_famille: Literal["C", "M", "P", "D", "V"] = Field(
        ..., 
        alias="situation_du_foyer", 
        description="C: Célibataire, M: Marié, P: Pacsé, D: Divorcé, V: Veuf."
    )
    annee_revenus: int = Field(
        ..., 
        alias="annee_des_revenus", 
        ge=2020, 
        le=2030,
        description="L'année fiscale concernée par la déclaration."
    )

    @field_validator("nombre_parts")
    @classmethod
    def valider_quarts_de_parts(cls, value: float) -> float:
        """
        En France, le quotient familial progresse par demi-parts (0.5) 
        ou par quarts de parts (0.25) en cas de garde alternée.
        Tout autre décimal (ex: 1.33) est une erreur d'extraction de l'OCR.
        """
        if (value * 100) % 25 != 0:
            raise ValueError(
                f"Le nombre de parts ({value}) est invalide. "
                "En France, il doit obligatoirement être un multiple de 0.25."
            )
        return value

    @model_validator(mode="after")
    def valider_coherence_situation_parts(self) -> "DocumentFiscalModel":
        """
        Validation croisée : Un foyer marié (M) ou pacsé (P) ne peut pas 
        techniquement posséder moins de 2 parts fiscales de base.
        """
        if self.situation_famille in ["M", "P"] and self.nombre_parts < 2.0:
            raise ValueError(
                f"Incohérence : Le foyer est déclaré Marié/Pacsé, "
                f"le nombre de parts ne peut pas être inférieur à 2.0 (trouvé: {self.nombre_parts})."
            )
        return self


def valider_extraction_fiscale(donnees_ocr: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fonction enveloppe pour sécuriser l'exécution, intercepter les erreurs 
    Pydantic et retourner un rapport exploitable par l'orchestrateur (LangGraph).
    """
    try:
        # Initialisation et validation stricte (supporte les alias)
        modele_valide = DocumentFiscalModel.model_validate(donnees_ocr)
        
        return {
            "valide": True,
            "donnees": modele_valide.model_dump(),  # Renvoie les clés normalisées (rfr, nombre_parts...)
            "erreur_code": None,
            "messages_erreur": []
        }
        
    except ValidationError as e:
        # Extraction et formatage propre des messages d'erreur pour le LLM ou les logs
        erreurs_formatees = []
        for err in e.errors():
            champ = " -> ".join(str(loc) for loc in err["loc"])
            message = err["msg"]
            erreurs_formatees.append(f"Erreur sur [{champ}] : {message}")
            
        return {
            "valide": False,
            "donnees": None,
            "erreur_code": "PYDANTIC_VALIDATION_ERROR",
            "messages_erreur": erreurs_formatees
        }
