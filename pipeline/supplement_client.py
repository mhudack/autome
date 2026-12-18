"""
Supplement catalog client for DSLD (NIH Dietary Supplement Label Database) and openFDA.

Fetches OTC supplement product data and seeds biomarker-to-supplement mappings.
"""

import json
import time
from typing import Optional

import requests
from tqdm import tqdm

from .database import get_connection

# API endpoints
DSLD_API_BASE = "https://api.ods.od.nih.gov/dsld/v9"
OPENFDA_API_BASE = "https://api.fda.gov/drug/label.json"

# Rate limiting: 0.5s between requests
REQUEST_DELAY = 0.5

# Default ingredients to index
DEFAULT_INGREDIENTS = [
    "vitamin d", "vitamin d3", "cholecalciferol",
    "vitamin b12", "methylcobalamin", "cyanocobalamin",
    "folate", "methylfolate", "folic acid",
    "iron", "ferrous sulfate", "ferrous bisglycinate",
    "magnesium", "magnesium glycinate", "magnesium citrate",
    "zinc", "zinc picolinate",
    "calcium", "calcium citrate",
    "omega-3", "fish oil", "EPA", "DHA",
    "curcumin", "turmeric",
    "selenium",
    "iodine",
    "berberine",
    "chromium", "chromium picolinate",
    "vitamin a", "retinol", "beta-carotene",
    "vitamin b6", "pyridoxine",
]


def fetch_dsld_products(ingredient: str, limit: int = 10) -> list[dict]:
    """Search DSLD API for supplement products by ingredient name.

    Args:
        ingredient: Ingredient name to search for
        limit: Maximum number of products to return

    Returns:
        List of product dictionaries
    """
    try:
        url = f"{DSLD_API_BASE}/browse-products"
        params = {
            "ingredient": ingredient,
            "rows": limit,
            "format": "json",
        }
        response = requests.get(url, params=params, timeout=15)
        response.raise_for_status()
        data = response.json()

        products = []
        items = data if isinstance(data, list) else data.get("products", data.get("results", []))
        if isinstance(items, dict):
            items = items.get("products", [])

        for item in items[:limit]:
            product = {
                "source": "dsld",
                "source_id": str(item.get("dsld_id", item.get("id", ""))),
                "name": item.get("product_name", item.get("name", "Unknown")),
                "brand": item.get("brand_name", item.get("brand", "")),
                "ingredients_json": json.dumps(item.get("ingredients", [])),
                "serving_size": item.get("serving_size", ""),
                "claims": item.get("claims", ""),
                "warnings": item.get("caution", item.get("warnings", "")),
                "label_url": item.get("label_url", ""),
            }
            products.append(product)

        return products
    except requests.RequestException as e:
        print(f"  DSLD API error for '{ingredient}': {e}")
        return []
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        print(f"  DSLD parse error for '{ingredient}': {e}")
        return []


def fetch_openfda_otc(ingredient: str, limit: int = 5) -> list[dict]:
    """Search openFDA for OTC drug labels containing an ingredient.

    Args:
        ingredient: Ingredient name to search for
        limit: Maximum number of products to return

    Returns:
        List of product dictionaries
    """
    try:
        params = {
            "search": f'openfda.product_type:"OTC" AND active_ingredient:"{ingredient}"',
            "limit": limit,
        }
        response = requests.get(OPENFDA_API_BASE, params=params, timeout=15)
        response.raise_for_status()
        data = response.json()

        products = []
        for result in data.get("results", [])[:limit]:
            openfda = result.get("openfda", {})
            brand_names = openfda.get("brand_name", [])
            name = brand_names[0] if brand_names else result.get("id", "Unknown OTC Product")

            active_ingredients = result.get("active_ingredient", [])
            warnings_list = result.get("warnings", [])
            indications = result.get("indications_and_usage", [])

            product = {
                "source": "openfda",
                "source_id": result.get("id", openfda.get("application_number", [""])[0]),
                "name": name,
                "brand": openfda.get("manufacturer_name", [""])[0] if openfda.get("manufacturer_name") else "",
                "ingredients_json": json.dumps(active_ingredients),
                "serving_size": "",
                "claims": "; ".join(indications) if indications else "",
                "warnings": "; ".join(warnings_list) if warnings_list else "",
                "label_url": "",
            }
            products.append(product)

        return products
    except requests.RequestException as e:
        print(f"  openFDA API error for '{ingredient}': {e}")
        return []
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        print(f"  openFDA parse error for '{ingredient}': {e}")
        return []


def _normalize_ingredient_key(name: str) -> str:
    """Normalize ingredient name to a key for deduplication."""
    return name.lower().strip().replace("-", "_").replace(" ", "_")


def import_supplement_catalog(ingredients: Optional[list[str]] = None, db_path=None) -> int:
    """Fetch products for key supplement ingredients from DSLD and openFDA.

    Batch inserts into supplement_products and supplement_ingredient_index.

    Args:
        ingredients: List of ingredient names to search (defaults to DEFAULT_INGREDIENTS)
        db_path: Optional database path

    Returns:
        Total number of products imported
    """
    if ingredients is None:
        ingredients = DEFAULT_INGREDIENTS

    conn = get_connection(db_path)
    total_imported = 0

    print(f"Importing supplement catalog for {len(ingredients)} ingredients...")

    for ingredient in tqdm(ingredients, desc="Fetching supplements"):
        ingredient_key = _normalize_ingredient_key(ingredient)

        # Fetch from DSLD
        dsld_products = fetch_dsld_products(ingredient)
        time.sleep(REQUEST_DELAY)

        # Fetch from openFDA
        fda_products = fetch_openfda_otc(ingredient)
        time.sleep(REQUEST_DELAY)

        all_products = dsld_products + fda_products

        for product in all_products:
            try:
                # Insert product (skip duplicates)
                conn.execute("""
                    INSERT INTO supplement_products
                    (source, source_id, name, brand, ingredients_json,
                     serving_size, claims, warnings, label_url)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (source, source_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        brand = EXCLUDED.brand,
                        ingredients_json = EXCLUDED.ingredients_json,
                        serving_size = EXCLUDED.serving_size,
                        claims = EXCLUDED.claims,
                        warnings = EXCLUDED.warnings,
                        label_url = EXCLUDED.label_url,
                        fetched_at = CURRENT_TIMESTAMP
                """, (
                    product["source"],
                    product["source_id"],
                    product["name"],
                    product["brand"],
                    product["ingredients_json"],
                    product["serving_size"],
                    product["claims"],
                    product["warnings"],
                    product["label_url"],
                ))

                # Get the product ID
                row = conn.execute("""
                    SELECT id FROM supplement_products
                    WHERE source = ? AND source_id = ?
                """, (product["source"], product["source_id"])).fetchone()

                if row:
                    product_id = row[0]
                    # Insert ingredient index entry
                    conn.execute("""
                        INSERT INTO supplement_ingredient_index
                        (ingredient_key, product_id)
                        VALUES (?, ?)
                        ON CONFLICT (ingredient_key, product_id) DO NOTHING
                    """, (ingredient_key, product_id))

                    total_imported += 1

            except Exception as e:
                print(f"  Error inserting product '{product.get('name', '?')}': {e}")
                continue

        conn.commit()

    # Print summary
    product_count = conn.execute("SELECT COUNT(*) FROM supplement_products").fetchone()[0]
    index_count = conn.execute("SELECT COUNT(*) FROM supplement_ingredient_index").fetchone()[0]
    print(f"\nDone! {total_imported} product-ingredient entries imported")
    print(f"  Total products: {product_count}")
    print(f"  Total ingredient index entries: {index_count}")

    conn.close()
    return total_imported


def seed_biomarker_mappings(conn=None, db_path=None) -> int:
    """Populate biomarker_supplement_mappings with curated knowledge base.

    Args:
        conn: Optional existing database connection
        db_path: Optional database path (used if conn is None)

    Returns:
        Number of mappings inserted
    """
    if conn is None:
        conn = get_connection(db_path)

    mappings = [
        # Vitamins & Minerals — low values
        ("Vitamin D", "L", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Vitamins & Minerals",
         "1000-5000 IU daily", "Cholecalciferol (D3)",
         "Low vitamin D is associated with bone loss, immune dysfunction, and fatigue. D3 is the preferred supplemental form.",
         "strong"),
        ("25-Hydroxyvitamin D", "L", "vitamin_d3", "Vitamin D3 (Cholecalciferol)", "Vitamins & Minerals",
         "1000-5000 IU daily", "Cholecalciferol (D3)",
         "Low 25(OH)D indicates vitamin D deficiency. Supplementation with D3 improves serum levels effectively.",
         "strong"),
        ("Vitamin B12", "L", "methylcobalamin", "Methylcobalamin (B12)", "Vitamins & Minerals",
         "1000-2000 mcg daily", "Methylcobalamin (sublingual preferred)",
         "Low B12 can cause fatigue, neurological symptoms, and macrocytic anemia. Methylcobalamin is the active form.",
         "strong"),
        ("Folate", "L", "methylfolate", "L-Methylfolate (5-MTHF)", "Vitamins & Minerals",
         "400-800 mcg daily", "L-Methylfolate (5-MTHF)",
         "Low folate impairs methylation and DNA synthesis. Methylfolate bypasses MTHFR polymorphisms.",
         "strong"),
        ("Folic Acid", "L", "methylfolate", "L-Methylfolate (5-MTHF)", "Vitamins & Minerals",
         "400-800 mcg daily", "L-Methylfolate (5-MTHF)",
         "Low folate status; methylfolate is preferred over folic acid especially with MTHFR variants.",
         "strong"),
        ("Iron", "L", "iron", "Iron", "Vitamins & Minerals",
         "18-27 mg daily", "Iron bisglycinate (better tolerated)",
         "Low iron can cause anemia, fatigue, and impaired cognition. Bisglycinate form minimizes GI side effects.",
         "strong"),
        ("Ferritin", "L", "iron", "Iron", "Vitamins & Minerals",
         "18-27 mg daily", "Iron bisglycinate (better tolerated)",
         "Low ferritin reflects depleted iron stores even before anemia develops.",
         "strong"),
        ("Magnesium", "L", "magnesium", "Magnesium", "Vitamins & Minerals",
         "200-400 mg daily", "Magnesium glycinate or citrate",
         "Low magnesium is linked to muscle cramps, poor sleep, and cardiovascular issues.",
         "moderate"),
        ("Zinc", "L", "zinc", "Zinc", "Vitamins & Minerals",
         "15-30 mg daily", "Zinc picolinate or zinc glycinate",
         "Low zinc impairs immune function, wound healing, and taste/smell.",
         "moderate"),
        ("Calcium", "L", "calcium", "Calcium", "Vitamins & Minerals",
         "500-1000 mg daily (in divided doses)", "Calcium citrate (better absorption)",
         "Low calcium risks bone density loss. Citrate form is better absorbed, especially with low stomach acid.",
         "moderate"),

        # Lipids — high values
        ("LDL Cholesterol", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids",
         "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil",
         "Omega-3 fatty acids can help reduce LDL cholesterol and triglycerides. EPA/DHA from marine sources have strongest evidence.",
         "strong"),
        ("Triglycerides", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids",
         "2000-4000 mg EPA+DHA daily", "High-EPA fish oil concentrate",
         "High-dose omega-3 (especially EPA) significantly reduces triglycerides by 15-30%.",
         "strong"),
        ("Total Cholesterol", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Lipids",
         "1000-2000 mg EPA+DHA daily", "Fish oil or algae oil",
         "Omega-3 may help improve lipid profile when total cholesterol is elevated.",
         "moderate"),

        # Inflammation
        ("hs-CRP", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Inflammation",
         "2000-3000 mg EPA+DHA daily", "High-EPA fish oil",
         "Omega-3 fatty acids have anti-inflammatory properties and can reduce hs-CRP levels.",
         "moderate"),
        ("hs-CRP", "H", "curcumin", "Curcumin (Turmeric Extract)", "Inflammation",
         "500-1000 mg daily", "Curcumin with piperine or liposomal form",
         "Curcumin has demonstrated anti-inflammatory effects in clinical trials, reducing CRP levels.",
         "moderate"),
        ("CRP", "H", "omega_3", "Omega-3 Fatty Acids (EPA/DHA)", "Inflammation",
         "2000-3000 mg EPA+DHA daily", "High-EPA fish oil",
         "Elevated CRP indicates inflammation; omega-3 helps modulate inflammatory pathways.",
         "moderate"),
        ("CRP", "H", "curcumin", "Curcumin (Turmeric Extract)", "Inflammation",
         "500-1000 mg daily", "Curcumin with piperine or liposomal form",
         "Curcumin reduces inflammatory markers including CRP.",
         "moderate"),

        # Thyroid
        ("TSH", "H", "selenium", "Selenium", "Thyroid",
         "100-200 mcg daily", "Selenomethionine",
         "High TSH suggests hypothyroidism. Selenium supports thyroid hormone conversion (T4 to T3) and reduces thyroid antibodies.",
         "moderate"),
        ("TSH", "H", "iodine", "Iodine", "Thyroid",
         "150-300 mcg daily", "Potassium iodide",
         "Iodine is essential for thyroid hormone synthesis. Deficiency can cause elevated TSH.",
         "moderate"),
        ("TSH", "L", "selenium", "Selenium", "Thyroid",
         "100-200 mcg daily", "Selenomethionine",
         "Low TSH may indicate hyperthyroidism. Selenium supports thyroid regulation and reduces oxidative stress.",
         "low"),

        # Metabolic
        ("HbA1c", "H", "berberine", "Berberine", "Metabolic",
         "500 mg 2-3 times daily", "Berberine HCl",
         "Berberine has demonstrated blood glucose-lowering effects comparable to metformin in some studies.",
         "moderate"),
        ("HbA1c", "H", "chromium", "Chromium", "Metabolic",
         "200-1000 mcg daily", "Chromium picolinate",
         "Chromium enhances insulin sensitivity and may help improve glycemic control.",
         "moderate"),
        ("Glucose", "H", "berberine", "Berberine", "Metabolic",
         "500 mg 2-3 times daily", "Berberine HCl",
         "Elevated fasting glucose may respond to berberine supplementation via AMPK activation.",
         "moderate"),
        ("Glucose", "H", "chromium", "Chromium", "Metabolic",
         "200-1000 mcg daily", "Chromium picolinate",
         "Chromium may improve glucose metabolism in those with elevated fasting glucose.",
         "low"),
    ]

    count = 0
    for mapping in mappings:
        try:
            conn.execute("""
                INSERT INTO biomarker_supplement_mappings
                (biomarker_name, flag_direction, ingredient_key, ingredient_name,
                 category, suggested_dose, suggested_form, reasoning, evidence_level)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (biomarker_name, flag_direction, ingredient_key)
                DO UPDATE SET
                    ingredient_name = EXCLUDED.ingredient_name,
                    category = EXCLUDED.category,
                    suggested_dose = EXCLUDED.suggested_dose,
                    suggested_form = EXCLUDED.suggested_form,
                    reasoning = EXCLUDED.reasoning,
                    evidence_level = EXCLUDED.evidence_level
            """, mapping)
            count += 1
        except Exception as e:
            print(f"  Error inserting mapping {mapping[0]}/{mapping[2]}: {e}")

    conn.commit()
    print(f"Seeded {count} biomarker-supplement mappings")
    return count
