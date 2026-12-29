# Monitoring LoRaWAN

Tableau de bord de capteurs LoRaWAN : température, humidité, luminosité, vibration et qualité radio.

`Capteurs → passerelle → The Things Network → webhook → Supabase → Streamlit`

## Fonctions

- État de chaque nœud (en ligne, en retard, hors ligne) et alertes sur seuils
- Courbes interactives de 6 heures à 90 jours (Plotly)
- Journée type, répartition, carte horaire et corrélations (Seaborn)
- Taux de réception, RSSI, SNR et marge de liaison
- Export CSV

## Lancer en local

```
pip install -r requirements.txt
streamlit run app.py
```

Sans clés, l'app affiche des données simulées. Pour les vraies données, copie
`secrets.example.toml` vers `.streamlit/secrets.toml` et complète-le.

## Déployer sur Streamlit Community Cloud

1. Sur share.streamlit.io, crée une app à partir de ce dépôt, avec `app.py` comme fichier principal.
2. Dans les réglages avancés, choisis Python 3.13 et colle les deux secrets.

## Base de données

`schema.sql` crée la table `uplinks` et la fonction appelée par le webhook TTN.
Remplace `CHANGE_MOI_SECRET` dans Supabase au moment de l'exécuter, jamais dans ce dépôt.

| Webhook TTN | Valeur |
|---|---|
| Base URL | `https://TON_PROJET.supabase.co/rest/v1/rpc` |
| Header `apikey` | clé `sb_publishable_...` |
| Header `x-ttn-secret` | le secret choisi dans `schema.sql` |
| Uplink message | `/ttn_uplink` |
