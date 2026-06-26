from moteur_fiscal import valider_extraction_fiscale

# Simulation 1 : Un dossier valide (Revenu modeste, parts cohérentes)
dossier_parfait = {
    "revenu_fiscal_de_reference": 9200,
    "nombre_de_parts_fiscales": 1.5,
    "situation_du_foyer": "C",
    "annee_des_revenus": 2024
}

# Simulation 2 : Erreur d'OCR (1.33 parts n'existe pas en France)
dossier_ocr_faussé = {
    "revenu_fiscal_de_reference": 9200,
    "nombre_de_parts_fiscales": 1.33, 
    "situation_du_foyer": "C",
    "annee_des_revenus": 2024
}

print("--- RÉSULTAT DOSSIER VALIDE ---")
print(valider_extraction_fiscale(dossier_parfait))

print("\n--- RÉSULTAT DOSSIER REJETÉ ---")
print(valider_extraction_fiscale(dossier_ocr_faussé))
