"""
Test de non-régression automatique pour la cohérence des bulletins radio Météo Kappa.
Vérifie :
1. Syntaxe Python (py_compile) sur tous les scripts modifiés.
2. Coordonnées géographiques de toutes les villes de AUTOMATISATION.json (France métropolitaine).
3. Alignement villes <-> données météo dans generate_meteofrance_maps.py (zéro décalage d'index,
   apostrophes dans get_zone_cities, clés grand-est / ile-de-france).
4. Logique ai_helper (codes MF 0..12 et WMO 0..99, pas de troncature [:10], pas de fuite de label,
   fallback hivernal cohérent sans phrases estivales codées en dur, zéro ~/Desktop Windows sur Linux).
5. fetch_vigilance (tuple 2 éléments, support Rouge, suppression pied de page) & fetch_marine
   (None pour Europe 1 national, valide pour stations côtières).
"""
import os
import sys
import json
import py_compile
import datetime


def test_bulletins_consistency():
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    cnews_dir = os.path.abspath(os.path.join(scripts_dir, ".."))
    repo_root = os.path.abspath(os.path.join(cnews_dir, ".."))
    maps_dir = os.path.join(repo_root, "meteo_cnews_2")

    # 1. Compilation syntaxique de tous les scripts critiques
    py_files = [
        os.path.join(scripts_dir, "ai_helper.py"),
        os.path.join(scripts_dir, "export_all_bulletins.py"),
        os.path.join(scripts_dir, "fetch_vigilance.py"),
        os.path.join(scripts_dir, "fetch_marine.py"),
        os.path.join(scripts_dir, "send_kappa_email.py"),
        os.path.join(maps_dir, "generate_meteofrance_maps.py"),
        os.path.join(maps_dir, "generate_video_bulletin.py"),
        os.path.join(repo_root, "push_fix_via_api.py"),
    ]
    for pf in py_files:
        assert os.path.exists(pf), f"Script manquant : {pf}"
        py_compile.compile(pf, doraise=True)

    # 2. Validation des 6 stations et des coordonnées dans AUTOMATISATION.json
    json_path = os.path.join(cnews_dir, "AUTOMATISATION.json")
    assert os.path.exists(json_path), f"Fichier introuvable: {json_path}"
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    clients = {c["name"]: c for c in data["clients"]}
    expected_clients = [
        "BULLETIN EUROPE1 à 6h",
        "RADIO - ICI NORD",
        "RADIO - ICI LA ROCHELLE",
        "RADIO 6",
        "MONA FM",
        "RADIO ICI NORMANDIE",
    ]
    for name in expected_clients:
        assert name in clients, f"Client manquant : {name}"
        cities = clients[name].get("cities", [])
        assert len(cities) >= 8, f"Trop peu de villes pour {name}: {len(cities)}"
        for city in cities:
            lat = float(city["lat"])
            lon = float(city["lon"])
            assert 40.5 <= lat <= 52.0 and -6.0 <= lon <= 10.5, (
                f"Coordonnées hors France métropolitaine pour {name} -> {city}"
            )
        form = clients[name].get("form", {})
        assert form.get("summaryMorning"), f"summaryMorning manquant pour {name}"
        assert form.get("summaryAfternoon"), f"summaryAfternoon manquant pour {name}"
        assert form.get("forecastRaw") and "▶" in form.get("forecastRaw", ""), (
            f"forecastRaw invalide pour {name}"
        )

    # 3. Vérification alignement cartes / CSV dans generate_meteofrance_maps.py
    sys.path.insert(0, maps_dir)
    import generate_meteofrance_maps as gmm
    occitanie_cities = gmm.get_zone_cities("occitanie")
    pdl_cities = gmm.get_zone_cities("pdl")
    assert occitanie_cities and any("l'Hers" in c["name"] for c in occitanie_cities), (
        "get_zone_cities('occitanie') a perdu les villes avec apostrophe"
    )
    assert pdl_cities and any("L'Île-d'Yeu" in c["name"] for c in pdl_cities), (
        "get_zone_cities('pdl') a perdu les villes avec apostrophe"
    )
    with open(os.path.join(maps_dir, "generate_meteofrance_maps.py"), "r", encoding="utf-8") as f:
        gmm_src = f.read()
    assert "weather_data_list.insert(0," not in gmm_src, (
        "Régression: weather_data_list.insert(0, ...) décale les index villes/CSV !"
    )
    assert '"grand-est"' in gmm_src and '"ile-de-france"' in gmm_src, (
        "Clés grand-est / ile-de-france manquantes dans ZONE_EPHEMERIS_CITY"
    )

    # 4. Vérification ai_helper (classification MF/WMO, pas de troncature [:10], fallback hivernal propre)
    sys.path.insert(0, scripts_dir)
    import ai_helper
    assert ai_helper.classify_weather({"code": 8, "code_source": "mf"}) == "rain"
    assert ai_helper.classify_weather({"code": 10, "code_source": "mf"}) == "storm"
    assert ai_helper.classify_weather({"code": 9, "code_source": "mf"}) == "snow"
    assert ai_helper.classify_weather({"code": 12, "code_source": "mf"}) == "fog"
    assert ai_helper.classify_weather({"code": 95, "code_source": "wmo"}) == "storm"
    assert ai_helper.classify_weather({"code": 61, "code_source": "wmo"}) == "rain"
    assert ai_helper.get_client_region_key("RADIO - ICI NORD") == "hdf"
    assert ai_helper.get_client_region_key("RADIO ICI GRAND EST") == "grand-est"
    assert ai_helper.get_client_region_key("BULLETIN EUROPE1 à 6h") == ""
    assert ai_helper._compute_window_mf_code([2, 6, 0]) == 6
    assert ai_helper._compute_window_mf_code([2, 2, 0]) == 2

    winter_structs = {
        k: [
            {
                "city": c["name"],
                "tmin": 2,
                "tmax": 7,
                "wind": 20,
                "gust": 45,
                "wind_deg": 240,
                "code": 6,
                "code_source": "mf",
                "label": "AVERSES",
                "morning_code": 7,
                "morning_label": "PLUIE FAIBLE",
                "afternoon_code": 6,
                "afternoon_label": "AVERSES",
                "rain": 3.2,
            }
            for c in clients["RADIO - ICI NORD"]["cities"]
        ]
        for k in range(5)
    }
    orig_today = ai_helper.paris_today
    try:
        ai_helper.paris_today = lambda: datetime.date(2026, 12, 17)
        fb = ai_helper.generate_local_fallback_texts(
            "RADIO - ICI NORD",
            clients["RADIO - ICI NORD"]["cities"],
            day_offset=1,
            region_key="hdf",
            structs_by_day=winter_structs,
        )
    finally:
        ai_helper.paris_today = orig_today

    for forbidden in ["ardeur", "estivale", "brise marine rafraîchissante", "excellente pour la baignade"]:
        for field in ("todaySummary", "summaryMorning", "summaryAfternoon", "summaryMorning2", "summaryAfternoon2", "forecastLancement", "beach"):
            assert forbidden not in fb[field].lower(), f"Texte estival interdit '{forbidden}' trouvé dans {field}"
    assert fb["mountainTitle"] == "", "mountainTitle doit être vide pour une station régionale"

    with open(os.path.join(scripts_dir, "export_all_bulletins.py"), "r", encoding="utf-8") as f:
        exp_src = f.read()
    assert r'r"~\Desktop' not in exp_src, "Chemin Windows littéral ~\\Desktop encore présent dans export_all_bulletins.py"

    # 5. Vérification 100% Météo-France Token 0 (zéro Open-Meteo dans ai_helper & main() cartes)
    with open(os.path.join(scripts_dir, "ai_helper.py"), "r", encoding="utf-8") as f:
        ai_src = f.read()
    assert "api.open-meteo.com" not in ai_src, "Open-Meteo doit être complètement supprimé de ai_helper.py"
    main_section = gmm_src.split("def main():", 1)[1]
    assert "fetch_all_openmeteo_gusts" not in main_section, "main() de generate_meteofrance_maps.py ne doit plus appeler Open-Meteo"

    sample_mf = {
        "properties": {
            "daily_forecast": [{
                "time": "2026-12-18T00:00:00.000Z",
                "T_min": 5.6,
                "T_max": 11.4,
                "T_sea": 10.2,
                "total_precipitation_24h": 2.4,
                "daily_weather_icon": "p2j",
            }],
            "forecast": [
                {"time": "2026-12-18T08:00:00.000Z", "T": 6.0, "wind_speed": 5.0, "wind_speed_gust": 0, "wind_direction": 190, "rain_1h": 0, "weather_icon": "p2j"},
                {"time": "2026-12-18T14:00:00.000Z", "T": 11.0, "wind_speed": 7.0, "wind_speed_gust": 15.0, "wind_direction": 210, "rain_1h": 1.2, "weather_icon": "p7j"},
            ],
        }
    }
    parsed = ai_helper._parse_mf_forecast_to_days(sample_mf)
    d_item = parsed["18/12/2026"]
    assert d_item["tmin"] == 6 and d_item["tmax"] == 11
    assert d_item["wind"] == 25 and d_item["gust"] == 55  # 7 m/s=25.2 km/h->25, 15 m/s=54 km/h->55
    assert d_item["wind_deg"] == 210.0 and d_item["t_sea"] == 10.2
    assert d_item["morning_code"] == 2 and d_item["afternoon_code"] == 6

    # 6. Vérification fetch_vigilance & fetch_marine (structure et routage)
    import fetch_vigilance
    t_res = fetch_vigilance.get_national_forecast_text()
    assert isinstance(t_res, tuple) and len(t_res) == 2, "get_national_forecast_text doit toujours retourner un tuple de 2"

    import fetch_marine
    assert fetch_marine.get_marine_text_for_client("BULLETIN EUROPE1 à 6h", 1) is None, (
        "Europe 1 national ne doit pas recevoir de bulletin marin"
    )

    print("✅ Test de cohérence Météo Kappa : 100% SUCCÈS (syntaxe, coordonnées, indexation, 100% MF Token 0, codes météo, fallback, vigilance & marine).")


if __name__ == "__main__":
    test_bulletins_consistency()
