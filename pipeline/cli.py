#!/usr/bin/env python3

"""Command-line interface for the DNA analysis pipeline."""

import argparse
import json
import sys
from pathlib import Path

from .database import init_database, get_connection, get_variant_count, get_annotated_count
from .snpedia_client import annotate_variants_from_snpedia, fetch_snpedia_catalog
from .clinvar_client import import_clinvar_annotations, annotate_variants_from_clinvar
from .pharmgkb_client import import_pharmgkb_annotations
from .gwas_client import import_gwas_annotations
from .clingen_client import import_clingen_annotations
from .oura_client import OuraClient, sync_oura_data, OuraAuthError
from .supplement_client import import_supplement_catalog, seed_biomarker_mappings


def cmd_parse_vcf(args):
    """Load a VCF for one person through the same worker the upload page runs.

    The SQLite-era `parse_vcf_to_database` wrote rows with no owner; this
    goes through the canonical loader (backend/services/genome_store.py):
    the import lock, the genome_sources row, the primary-genome rule, QC and
    the downstream stages. The worker deletes its input on success, so it
    is given a copy, never the file named here."""
    import shutil
    import tempfile
    import uuid
    from datetime import datetime

    vcf_path = Path(args.vcf_file)
    if not vcf_path.exists():
        print(f"Error: VCF file not found: {vcf_path}")
        sys.exit(1)
    uid = _person_id(args.email)

    from backend.database import get_db_context
    from backend.routers.upload import _process_vcf_background
    from backend.services.annotation_runs import sha256_of

    scratch = Path(tempfile.mkdtemp(prefix="cli_vcf_"))
    copy = scratch / (f"dna_{uuid.uuid4()}" + (".vcf.gz" if vcf_path.name.endswith(".gz") else ".vcf"))
    shutil.copyfile(vcf_path, copy)
    job_id = str(uuid.uuid4())
    with get_db_context() as conn:
        conn.execute("""
            INSERT INTO upload_jobs (id, user_id, job_type, status, filename, file_path, created_at, file_sha256)
            VALUES (?, ?, 'vcf', 'pending', ?, ?, ?, ?)
        """, (job_id, uid, vcf_path.name, str(copy), datetime.now().isoformat(), sha256_of(copy)))
        conn.commit()
    print(f"Loading {vcf_path} for user {uid} as job {job_id}")
    try:
        _process_vcf_background(job_id, str(copy), uid)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    with get_db_context() as conn:
        row = conn.execute("SELECT status, error_message FROM upload_jobs WHERE id = ?", (job_id,)).fetchone()
    print(f"{row['status']}: {row['error_message']}" if row else "job record missing")
    if not row or row["status"] != "completed":
        sys.exit(1)


def cmd_fetch_snpedia(args):
    """Fetch SNPedia annotations."""
    db_path = Path(args.database) if args.database else None

    print("Fetching SNPedia annotations...")

    count = annotate_variants_from_snpedia(
        db_path=db_path,
        limit=args.limit,
        user_id=_person_id(args.email) if getattr(args, 'email', None) else None,
    )

    print(f"\nDone! Added {count:,} annotations")


def cmd_status(args):
    """Show pipeline status and statistics."""
    db_path = Path(args.database) if args.database else None
    conn = get_connection(db_path)

    print("=" * 50)
    print("FullDNA Pipeline Status")
    print("=" * 50)

    # Variant counts
    try:
        total_variants = get_variant_count(conn)
        print(f"\nVariants in database: {total_variants:,}")

        # Count with rsIDs
        cursor = conn.execute("SELECT COUNT(*) FROM variants WHERE rsid IS NOT NULL")
        with_rsid = cursor.fetchone()[0]
        print(f"Variants with rsID: {with_rsid:,} ({100*with_rsid/total_variants:.1f}%)")

    except Exception as e:
        print(f"\nVariants: Not yet imported")

    # Annotation counts
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM snpedia_annotations")
        anno_count = cursor.fetchone()[0]
        print(f"\nSNPedia annotations: {anno_count:,}")

        # High-magnitude counts
        cursor = conn.execute(
            "SELECT COUNT(*) FROM snpedia_annotations WHERE magnitude >= 3"
        )
        high_mag = cursor.fetchone()[0]
        print(f"High importance (mag >= 3): {high_mag:,}")

        cursor = conn.execute(
            "SELECT COUNT(*) FROM snpedia_annotations WHERE repute = 'bad'"
        )
        bad_repute = cursor.fetchone()[0]
        print(f"'Bad' repute: {bad_repute:,}")

    except Exception as e:
        print(f"\nSNPedia annotations: Not yet fetched")

    # ClinVar annotation counts
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM clinvar_annotations")
        clinvar_count = cursor.fetchone()[0]
        print(f"\nClinVar annotations: {clinvar_count:,}")

        # Pathogenic counts
        cursor = conn.execute("""
            SELECT COUNT(*) FROM clinvar_annotations
            WHERE clinical_significance LIKE '%athogenic%'
        """)
        pathogenic = cursor.fetchone()[0]
        print(f"Pathogenic variants: {pathogenic:,}")

        # Matching variants count
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT v.id)
            FROM variants v
            JOIN clinvar_annotations c ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
        """)
        matched = cursor.fetchone()[0]
        print(f"Your variants with ClinVar data: {matched:,}")

    except Exception as e:
        print(f"\nClinVar annotations: Not yet imported")

    # PharmGKB annotation counts
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM pharmgkb_annotations")
        pharmgkb_count = cursor.fetchone()[0]
        print(f"\nPharmGKB annotations: {pharmgkb_count:,}")

        # Unique drugs
        cursor = conn.execute("SELECT COUNT(DISTINCT drug) FROM pharmgkb_annotations")
        drug_count = cursor.fetchone()[0]
        print(f"Unique drugs: {drug_count:,}")

        # Matching variants count
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT v.id)
            FROM variants v
            JOIN pharmgkb_annotations p ON LOWER(v.rsid) = p.rsid
        """)
        matched = cursor.fetchone()[0]
        print(f"Your variants with drug interactions: {matched:,}")

    except Exception as e:
        print(f"\nPharmGKB annotations: Not yet imported")

    # GWAS Catalog counts
    try:
        cursor = conn.execute("SELECT COUNT(*) FROM gwas_associations")
        gwas_count = cursor.fetchone()[0]
        print(f"\nGWAS associations: {gwas_count:,}")

        # Unique traits
        cursor = conn.execute("SELECT COUNT(DISTINCT trait) FROM gwas_associations")
        trait_count = cursor.fetchone()[0]
        print(f"Unique traits/diseases: {trait_count:,}")

        # Matching variants count
        cursor = conn.execute("""
            SELECT COUNT(DISTINCT v.id)
            FROM variants v
            JOIN gwas_associations g ON LOWER(v.rsid) = g.rsid
        """)
        matched = cursor.fetchone()[0]
        print(f"Your variants with GWAS data: {matched:,}")

    except Exception as e:
        print(f"\nGWAS associations: Not yet imported")

    # Processing status
    print("\n" + "-" * 50)
    print("Processing Tasks:")
    try:
        cursor = conn.execute("""
            SELECT task_name, status, progress_current, progress_total
            FROM processing_status
        """)
        for row in cursor:
            pct = (100 * row['progress_current'] / row['progress_total']
                   if row['progress_total'] > 0 else 0)
            print(f"  {row['task_name']}: {row['status']} "
                  f"({row['progress_current']:,}/{row['progress_total']:,} = {pct:.1f}%)")
    except:
        print("  No tasks recorded yet")

    print("=" * 50)
    conn.close()


def cmd_import_clinvar(args):
    """Import ClinVar annotations.

    The default rebuilds from the GRCh38 VCF, normalized with bcftools, one
    row per allele (pipeline/clinvar_vcf.py). `--from-summary` is the old
    variant_summary.txt loader, kept for a machine without bcftools; it is
    the source of the ref = alt rows and the rsID-only join's raw material.
    """
    db_path = Path(args.database) if args.database else None

    if args.from_summary:
        print("Importing ClinVar annotations from variant_summary...")
        count = import_clinvar_annotations(
            db_path=db_path,
            force_refresh=args.force,
            assembly=args.assembly,
            resume=args.resume
        )
    else:
        from pipeline.clinvar_vcf import rebuild_clinvar
        print("Rebuilding ClinVar annotations from the GRCh38 VCF...")
        result = rebuild_clinvar(force_download=args.force, log=print,
                                 allow_shrink=getattr(args, "allow_shrink", False))
        count = result["loaded"]
        # ClinGen's rsIDs come from ClinVar's variation ids; a rebuild is
        # what changes them.
        try:
            from pipeline.clingen_client import backfill_clingen_rsids
            backfill_clingen_rsids(db_path)
        except Exception as e:  # noqa: BLE001 — no ClinGen import yet, or its table is absent
            print(f"ClinGen rsID backfill skipped ({e})")

    print(f"\nDone! Imported {count:,} ClinVar annotations")

    # Three full joins of every person's variants against ClinVar, to print
    # two counts; it writes nothing, and its cost grows with every genome
    # loaded. Opt-in only (HUD-73).
    if args.report:
        print("\nMatching variants to ClinVar...")
        stats = annotate_variants_from_clinvar(db_path)
        print(f"\nMatched {stats['rsid_matches']:,} variants by rsID")
        print(f"Matched {stats['position_matches']:,} variants by position")


def cmd_clinvar_decoys(args):
    """List ClinVar P/LP entries that share an rsID with a carried variant
    but are a different allele — what an rsID-only join would have
    reported. Audit only."""
    from backend.database import get_db_context
    with get_db_context() as conn:
        row = conn.execute("SELECT id FROM users WHERE email = ?", (args.email,)).fetchone()
        if not row:
            print("no user with that email")
            sys.exit(2)
        rows = conn.execute("""
            SELECT rsid, chrom, pos, carried_ref, carried_alt, genotype,
                   carried_significance, decoy_ref, decoy_alt, decoy_significance,
                   decoy_review_stars, gene_symbol
            FROM user_clinvar_rsid_decoys WHERE user_id = ?
            ORDER BY gene_symbol, chrom, pos
        """, (row["id"],)).fetchall()
    print(f"{len(rows)} decoy entries (rsID shared, allele not carried)")
    for r in rows:
        print(f"  {r['rsid']:<14} {r['gene_symbol'] or '-':<12} carries {r['carried_ref']}>{r['carried_alt']} "
              f"({r['carried_significance'] or 'not in ClinVar'}); label came from "
              f"{r['decoy_ref']}>{r['decoy_alt']} {r['decoy_significance']} "
              f"[{r['decoy_review_stars'] if r['decoy_review_stars'] is not None else '?'} star]")


def cmd_snpedia_genotypes(args):
    """Orientation for every SNPedia row, then the person's genotype pages."""
    from pipeline.snpedia_genotypes import backfill_orientation, fetch_user_genotype_pages
    backfill_orientation(log=print, fetch_missing=not args.cache_only)
    if args.email:
        from backend.database import get_db_context
        with get_db_context() as conn:
            row = conn.execute("SELECT id FROM users WHERE email = ?", (args.email,)).fetchone()
        if not row:
            print("no user with that email"); sys.exit(2)
        fetch_user_genotype_pages(row["id"], log=print, limit=args.limit)


def cmd_refresh_allele_matches(args):
    """Rebuild user_allele_matches for one person, or for everyone with variants."""
    from backend.services.allele_matches import refresh_allele_matches, refresh_all_allele_matches
    if args.all:
        print(refresh_all_allele_matches(log=print))
        return
    if not args.email:
        print("refresh-allele-matches needs --email or --all"); sys.exit(2)
    print(refresh_allele_matches(_person_id(args.email), log=print))


def cmd_assertion_sites(args):
    """Write the sites the product asserts about as a BED for samtools depth / mosdepth."""
    from backend.database import get_db_connection
    from pipeline.depth import assertion_sites, write_bed
    conn = get_db_connection()
    try:
        sites = assertion_sites(conn, log=print)
    finally:
        conn.close()
    out = Path(args.out) if args.out else Path("assertion-sites.bed")
    with open(out, "w") as f:
        n = write_bed(sites, f)
    print(f"{n:,} sites → {out}")
    print("Where the CRAM is:  samtools depth -a -b", out.name, "--reference hg38.fa SAMPLE.cram > depth.tsv")


def cmd_import_depth(args):
    """Import samtools depth / mosdepth output for one person, then recompute APOE and PharmCAT depth checks."""
    from backend.database import get_db_connection
    from pipeline.depth import after_depth_loaded, import_depth
    uid = _person_id(args.email)
    conn = get_db_connection()
    try:
        print(import_depth(conn, uid, args.path, log=print, only_sites=not args.all_sites))
        print(after_depth_loaded(conn, uid, log=print))
    finally:
        conn.close()


def cmd_bundle_depth(args):
    """Backfill a .genome bundle's gVCF block depth for a genome already
    loaded (HUD-321). See pipeline/bundle_backfill.py for the three steps."""
    from pipeline import bundle_backfill as BB
    if args.action == "export-sites":
        from backend.database import get_db_connection
        from pipeline.depth import assertion_loci
        conn = get_db_connection()
        try:
            sites = assertion_loci(conn, log=print)
        finally:
            conn.close()
        out = Path(args.out or "sites.tsv.gz")
        print(f"{BB.write_sites(sites, out):,} sites → {out}")
        return
    if args.action == "extract":
        if not args.bundle or not args.sites or not args.out_dir:
            print("bundle-depth extract needs BUNDLE, --sites and --out-dir"); sys.exit(2)
        BB.extract(Path(args.bundle), BB.read_sites(Path(args.sites)), Path(args.out_dir),
                   quality=not args.no_quality, verify_hashes=not args.no_verify)
        return
    if args.user_id is None:
        print(f"bundle-depth {args.action} needs --user-id"); sys.exit(2)
    if args.action == "load":
        if not args.dir:
            print("bundle-depth load needs --dir"); sys.exit(2)
        print(BB.load(args.user_id, Path(args.dir), with_quality=args.with_quality, dry_run=args.dry_run))
        return
    if args.action == "run":
        if not args.bundle:
            print("bundle-depth run needs BUNDLE"); sys.exit(2)
        import tempfile
        from backend.database import get_db_connection
        from pipeline.depth import assertion_loci
        conn = get_db_connection()
        try:
            sites = assertion_loci(conn, log=print)
        finally:
            conn.close()
        with tempfile.TemporaryDirectory(prefix="bundle_depth_") as tmp:
            BB.extract(Path(args.bundle), sites, Path(tmp), quality=args.with_quality,
                       verify_hashes=not args.no_verify)
            print(BB.load(args.user_id, Path(tmp), with_quality=args.with_quality, dry_run=args.dry_run))
        return
    print(f"unknown action {args.action}"); sys.exit(2)


def cmd_apoe(args):
    """Call the APOE ε diplotype from rs429358 and rs7412 for one person."""
    from backend.database import get_db_connection
    from backend.services.apoe import refresh_apoe, summary_text
    uid = _person_id(args.email)
    conn = get_db_connection()
    try:
        print(summary_text(refresh_apoe(conn, uid)))
    finally:
        conn.close()


def cmd_genome_qc(args):
    """Compute and store the genotype QC report for one person's loaded genome."""
    from backend.database import get_db_connection
    from backend.services.genome_qc import run_qc
    uid = _person_id(args.email)
    conn = get_db_connection()
    try:
        r = run_qc(conn, uid, vcf_path=args.vcf, platform=args.platform, log=print)
        print({k: r.get(k) for k in ("status", "failures", "warnings", "titv", "het_hom", "call_rate",
                                     "sex_inferred", "sex_profile", "concordance", "build", "n_variants")})
    finally:
        conn.close()


def cmd_clinvar_clean(args):
    """Delete ClinVar rows with no classification ('-') or ref = alt; they were never findings."""
    from backend.database import get_db_connection
    conn = get_db_connection()
    try:
        n1 = conn.execute("DELETE FROM clinvar_annotations WHERE clinical_significance IN ('-', '.', '') "
                          "OR clinical_significance IS NULL").rowcount
        n2 = conn.execute("DELETE FROM clinvar_annotations WHERE ref = alt").rowcount
        conn.commit()
        print(f"removed {n1} rows with no classification and {n2} rows with ref = alt")
        try:
            from backend.services.genome_views import refresh_genome_views
            refresh_genome_views(log=print)
        except Exception as e:  # noqa: BLE001
            print(f"views not refreshed: {e}")
    finally:
        conn.close()


def cmd_import_dbsnp_merged(args):
    """Load dbSNP merged rsIDs (old -> current) so old catalog ids still join."""
    from backend.database import get_db_connection
    from pipeline.dbsnp_merged import import_merges
    conn = get_db_connection()
    try:
        print(import_merges(conn, args.path, release=args.release, log=print))
    finally:
        conn.close()


def cmd_biomarkers(args):
    """Canonicalize stored lab results (or revert), and list unmapped names."""
    from backend.database import get_db_connection
    from backend.services.biomarker_registry import canonicalize_rows, revert_rows, unmapped
    conn = get_db_connection()
    try:
        if args.revert:
            print(f"reverted {revert_rows(conn)} rows to the labs' own names and units")
        else:
            print(canonicalize_rows(conn, log=print))
        print("unmapped:", unmapped(conn))
    finally:
        conn.close()


def cmd_wgs_stages(args):
    """Run the WGS-only analyses stage (carrier panel, ACMG SF coverage, not-assessable states)."""
    from backend.database import get_db_connection
    from backend.services.wgs_stages import run_stage
    conn = get_db_connection()
    try:
        print(run_stage(conn, _person_id(args.email), log=print))
    finally:
        conn.close()


def cmd_absolute_risk(args):
    """Run the absolute-risk stage for one person."""
    from backend.database import get_db_connection
    from backend.services.absolute_risk import run_stage
    conn = get_db_connection()
    try:
        print(run_stage(conn, _person_id(args.email), region=args.region, log=print))
    finally:
        conn.close()


def cmd_prior_phenotype(args):
    """Evaluate every genetic prior against the observed measures, for one person or everyone."""
    from backend.database import get_db_connection
    from backend.services.prior_phenotype import run_stage, run_stage_for_all
    conn = get_db_connection()
    try:
        if args.all:
            print(f"evaluated for users: {sorted(run_stage_for_all(conn, log=print))}")
            return
        if not args.email:
            print("prior-phenotype needs --email or --all"); sys.exit(2)
        print(run_stage(conn, _person_id(args.email), log=print))
    finally:
        conn.close()


def cmd_prs_stage(args):
    """Run the PRS pipeline stage for one person or everyone with variants."""
    from backend.database import get_db_connection
    from backend.services.prs_stage import run_prs_stage, run_prs_stage_for_all, needs_rerun, config_hash
    from backend.services.pipeline_versions import set_version
    conn = get_db_connection()
    try:
        if args.all:
            done = run_prs_stage_for_all(conn, reason=args.reason or "manual (all)", log=print)
            set_version(conn, "prs_config", config_hash())
            print(f"scored users: {sorted(done)}")
            return
        if not args.email:
            print("prs-stage needs --email or --all"); sys.exit(2)
        uid = _person_id(args.email)
        why = needs_rerun(conn, uid)
        if why is None and not args.force:
            print("stored scores match the current config and genome; pass --force to re-score")
            return
        print(run_prs_stage(conn, uid, reason=args.reason or why or "manual", log=print))
    finally:
        conn.close()


def cmd_pgs_catalog_pull(args):
    """Pull the PGS Catalog (or load the vendored snapshot) into pgs_catalog_scores and reseed the overrides."""
    from backend.database import get_db_connection
    from backend.services import pgs_catalog as C
    if args.vendored:
        snap = C.load_snapshot(args.path)
        source = "vendored"
    else:
        snap = C.pull(log=print)
        source = "api"
        if args.save:
            print(f"snapshot saved to {C.save_snapshot(snap)}")
    conn = get_db_connection()
    try:
        conn.execute(C.SELECTED_VIEW_SQL)
        print(C.store_pull(conn, snap, source=source))
        print(json.dumps(C.selection_summary(conn), indent=2, default=str))
    finally:
        conn.close()


def cmd_pgs_selection(args):
    """Print the selected panel (pgs_selected) or export it for the runner."""
    from backend.database import get_db_connection
    from backend.services import pgs_catalog as C
    conn = get_db_connection()
    try:
        rows = C.selected(conn)
        if args.ids_out:
            with open(args.ids_out, "w") as f:
                f.write("\n".join(r["pgs_id"] for r in rows) + "\n")
            print(f"{len(rows)} ids → {args.ids_out}")
        print(json.dumps(C.selection_summary(conn), indent=2, default=str))
        if args.verbose:
            for r in rows:
                print(f"{r['pgs_id']}\t{r['panel']}\t{r['selected_by']}\t{r['training_n']}\t{r['n_variants']}\t{r['trait_name']}")
    finally:
        conn.close()


def cmd_pgs_import(args):
    """Import a pgsc_calc results tree into prs_scores for one person."""
    from backend.database import get_db_connection
    from backend.services.pgsc_import import import_run
    conn = get_db_connection()
    try:
        print(json.dumps(import_run(conn, _person_id(args.email), args.dir, sample=args.sample,
                                    reason=args.reason or "pgsc_calc import", log=print), indent=2, default=str))
    finally:
        conn.close()


def cmd_retier(args):
    """Re-tier every annotation table and every stored insight by rule; record the rule version."""
    from backend.database import get_db_connection
    from backend.services.evidence_tiers import TIER_RULES_VERSION, retier_annotations
    from backend.services.dna_insights import retier_insights
    from backend.services.pipeline_versions import set_version
    conn = get_db_connection()
    try:
        print(retier_annotations(conn, log=print))
        changed = retier_insights(conn, log=print)
        set_version(conn, "tier_rules", TIER_RULES_VERSION)
        print(f"tier rules {TIER_RULES_VERSION}; insights changed for users: {sorted(changed)}")
    finally:
        conn.close()


def cmd_audit_actions(args):
    """Dismiss open actions that trace to a non-T1 insight, recording why."""
    from backend.database import get_db_connection
    from backend.routers.actions import audit_actions
    uid = _person_id(args.email)
    conn = get_db_connection()
    try:
        print(audit_actions(conn, uid, log=print))
    finally:
        conn.close()


def cmd_import_pharmgkb(args):
    """Import PharmGKB drug-gene annotations."""
    db_path = Path(args.database) if args.database else None

    print("Importing PharmGKB annotations...")

    count = import_pharmgkb_annotations(
        db_path=db_path,
        force_refresh=args.force
    )

    if count == 0:
        # A zero-row "success" is how the dead api.pharmgkb.org host produced
        # a stage OK while importing nothing. Zero is a failure.
        raise SystemExit("PharmGKB import produced 0 annotations — treating as failure")
    print(f"\nDone! Imported {count:,} PharmGKB annotations")


def cmd_import_gwas(args):
    """Import GWAS Catalog trait associations."""
    db_path = Path(args.database) if args.database else None

    print("Importing GWAS Catalog associations...")

    count = import_gwas_annotations(
        db_path=db_path,
        force_refresh=args.force
    )

    print(f"\nDone! Imported {count:,} GWAS associations")


def cmd_import_clingen(args):
    """Import ClinGen expert-curated gene and variant data."""
    db_path = Path(args.database) if args.database else None

    print("Importing ClinGen annotations...")

    results = import_clingen_annotations(
        db_path=db_path,
        force_refresh=args.force
    )

    total = results.get('gene_validity', 0) + results.get('variant_pathogenicity', 0) + results.get('dosage_sensitivity', 0)
    print(f"\nDone! Imported {total:,} ClinGen records")


def _person_id(email: str) -> int:
    """The id behind the --user-email flag.

    The flag stays an address because that is what an operator knows; the
    pipeline works in ids. Resolving here keeps the address at the edge.
    """
    from backend.database import get_db_context
    with get_db_context() as conn:
        row = conn.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
    if not row:
        raise SystemExit("no user with that email")
    return row["id"]


def cmd_import_alphamissense(args):
    """Import AlphaMissense scores for the user's missense variants."""
    from .alphamissense_client import import_alphamissense
    count = import_alphamissense(
        db_path=Path(args.database) if args.database else None,
        user_id=_person_id(args.user_email),
        force_refresh=args.force,
    )
    print(f"\nDone! {count:,} scores imported")


def cmd_import_gnomad(args):
    """Seed the gnomAD frequency cache for every display-worthy variant."""
    from backend.database import get_db_connection
    from backend.services.gnomad import seed_cache

    conn = get_db_connection()
    try:
        seed_cache(conn, _person_id(args.user_email), rate_limit_s=args.rate_limit)
    finally:
        conn.close()


def cmd_import_gencode(args):
    """Import GENCODE v46 MANE Select gene/exon/splice coordinates."""
    from .gencode_client import import_gencode

    count = import_gencode(
        db_path=Path(args.database) if args.database else None,
        force_refresh=args.force,
        feather_path=args.path,
        log=print,
    )
    print(f"\nDone! Imported {count:,} GENCODE v46 features")


def cmd_import_alphagenome(args):
    """Seed AlphaGenome Variant Impact (AVI) scores for prioritized carried SNVs."""
    from backend.database import get_db_connection
    from .alphagenome_client import seed_alphagenome_avi

    conn = get_db_connection()
    try:
        stats = seed_alphagenome_avi(
            conn,
            _person_id(args.user_email),
            limit=args.limit,
            rate_limit_s=args.rate_limit,
            log=print,
        )
        print(f"\nDone! AlphaGenome AVI: {stats}")
    finally:
        conn.close()


def cmd_init(args):
    """Initialize the database."""
    db_path = Path(args.database) if args.database else None
    print("Initializing database...")
    conn = init_database(db_path)
    conn.close()
    print("Database initialized.")


def cmd_import_supplements(args):
    """Import supplement catalog from DSLD and openFDA."""
    db_path = Path(args.database) if args.database else None

    print("Importing supplement catalog...")

    # Seed biomarker mappings first
    conn = get_connection(db_path)
    count = seed_biomarker_mappings(conn=conn)
    print(f"Seeded {count} biomarker-supplement mappings")
    conn.close()

    # Import product catalog
    total = import_supplement_catalog(db_path=db_path)

    print(f"\nDone! Imported {total:,} supplement product entries")


def cmd_oura_auth(args):
    """Authorize with Oura Ring API."""
    try:
        client = OuraClient()
        if client.is_authenticated():
            print("Already authenticated with Oura!")
            print("Use --force to re-authorize.")
            if not args.force:
                return
        client.authorize()
    except OuraAuthError as e:
        print(f"Error: {e}")
        sys.exit(1)


def cmd_oura_sync(args):
    """Sync Oura Ring data."""
    db_path = Path(args.database) if args.database else None

    try:
        results = sync_oura_data(
            days=args.days,
            full_sync=args.full,
            conn=get_connection(db_path) if db_path else None
        )
    except OuraAuthError as e:
        print(f"Authentication error: {e}")
        print("Run 'python -m pipeline.cli oura-auth' first.")
        sys.exit(1)
    except Exception as e:
        print(f"Sync error: {e}")
        sys.exit(1)


def cmd_oura_status(args):
    """Show Oura sync status."""
    db_path = Path(args.database) if args.database else None
    conn = get_connection(db_path)

    print("=" * 50)
    print("Oura Ring Data Status")
    print("=" * 50)

    # Check sync state
    try:
        cursor = conn.execute("""
            SELECT data_type, last_sync_date, total_records
            FROM oura_sync_state
            ORDER BY data_type
        """)
        rows = cursor.fetchall()

        if rows:
            print("\nSync Status:")
            for row in rows:
                print(f"  {row['data_type']}: {row['total_records']:,} records (last sync: {row['last_sync_date']})")
        else:
            print("\nNo data synced yet. Run 'oura-sync' to fetch data.")
    except Exception as e:
        print(f"\nSync state not available: {e}")

    # Data counts
    tables = [
        ('oura_daily_sleep', 'Daily Sleep'),
        ('oura_daily_activity', 'Daily Activity'),
        ('oura_daily_readiness', 'Daily Readiness'),
        ('oura_heart_rate', 'Heart Rate'),
        ('oura_sleep_sessions', 'Sleep Sessions'),
    ]

    print("\nData in Database:")
    for table, name in tables:
        try:
            cursor = conn.execute(f"SELECT COUNT(*) FROM {table}")
            count = cursor.fetchone()[0]
            print(f"  {name}: {count:,} records")
        except:
            print(f"  {name}: No data")

    # Date range
    try:
        cursor = conn.execute("""
            SELECT MIN(day) as first, MAX(day) as last
            FROM oura_daily_sleep
        """)
        row = cursor.fetchone()
        if row and row['first']:
            print(f"\nDate Range: {row['first']} to {row['last']}")
    except:
        pass

    print("=" * 50)
    conn.close()


def main():
    parser = argparse.ArgumentParser(
        description="FullDNA Analysis Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    parser.add_argument(
        '-d', '--database',
        help="Path to SQLite database (default: data/dna.db)"
    )

    subparsers = parser.add_subparsers(dest='command', help='Commands')

    # init command
    am_parser = subparsers.add_parser('import-alphamissense',
                                      help='Import AlphaMissense scores for carried missense variants')
    am_parser.add_argument('--user-email', required=True)
    am_parser.add_argument('--force', action='store_true',
                           help='Re-download the scores file')

    gnomad_parser = subparsers.add_parser('import-gnomad',
                                           help='Seed gnomAD frequency cache via the API')
    gnomad_parser.add_argument('--user-email', required=True)
    gnomad_parser.add_argument('--rate-limit', type=float, default=4.0,
                               help='Seconds between API requests (default 4.0 — 1.0 trips gnomAD rate limiting)')

    gencode_parser = subparsers.add_parser('import-gencode',
                                           help='Import GENCODE v46 MANE Select gene/exon/splice coordinates')
    gencode_parser.add_argument('--force', action='store_true',
                                help='Re-download the GENCODE v46 feather file')
    gencode_parser.add_argument('--path', default=None,
                                help='Local GENCODE v46 feather file path (bypass download)')

    ag_parser = subparsers.add_parser('import-alphagenome',
                                      help='Seed AlphaGenome AVI scores for prioritized rare/VUS carried SNVs')
    ag_parser.add_argument('--user-email', required=True)
    ag_parser.add_argument('--limit', type=int, default=1500,
                           help='Max uncached candidate SNVs to score (default 1500)')
    ag_parser.add_argument('--rate-limit', type=float, default=0.1,
                           help='Seconds between API requests (default 0.1)')

    init_parser = subparsers.add_parser('init', help='Initialize database')

    # parse-vcf command
    vcf_parser = subparsers.add_parser('parse-vcf', help="Load a VCF as one person's genome (replaces it)")
    vcf_parser.add_argument('vcf_file', help='Path to VCF file')
    vcf_parser.add_argument('--email', required=True, help='Whose genome this is')

    # fetch-snpedia command
    snpedia_parser = subparsers.add_parser('fetch-snpedia',
                                           help='Fetch SNPedia annotations')
    snpedia_parser.add_argument('--limit', type=int,
                                help='Maximum number of SNPs to fetch')
    snpedia_parser.add_argument('--min-magnitude', type=float, default=0.0,
                                help='Minimum magnitude to store (default: 0)')
    snpedia_parser.add_argument('--email', default=None,
                                help='whose variants to scan (default: everyone with variants)')

    # import-clinvar command
    clinvar_parser = subparsers.add_parser('import-clinvar',
                                            help='Import ClinVar annotations')
    clinvar_parser.add_argument('--resume', action='store_true',
                                help='Continue an interrupted import from the last committed batch')
    clinvar_parser.add_argument('--force', action='store_true',
                                help='Force re-download and re-import')
    clinvar_parser.add_argument('--assembly', default='GRCh38',
                                choices=['GRCh37', 'GRCh38'],
                                help='Genome assembly (default: GRCh38)')
    clinvar_parser.add_argument('--report', action='store_true',
                                help="After the import, count every person's variants that match ClinVar "
                                     "(three full joins; prints counts, writes nothing)")
    clinvar_parser.add_argument('--allow-shrink', action='store_true',
                                help='Swap live even if the rebuild has fewer than 95%% of the live rows '
                                     '(otherwise refused, live table untouched)')
    # Kept so an old invocation still parses; skipping is now the default.
    clinvar_parser.add_argument('--skip-match', action='store_true', help=argparse.SUPPRESS)
    clinvar_parser.add_argument('--from-summary', action='store_true',
                                help='Load from variant_summary.txt (rsID-keyed, unnormalized) instead of the VCF')

    decoys_parser = subparsers.add_parser('clinvar-decoys',
                                          help='Audit: ClinVar P/LP entries sharing an rsID with a carried variant but not its allele')
    decoys_parser.add_argument('--email', required=True)
    decoys_parser.set_defaults(func=cmd_clinvar_decoys)

    sg_parser = subparsers.add_parser('snpedia-genotypes',
                                      help="SNPedia orientation backfill + the person's genotype pages")
    sg_parser.add_argument('--email', help='whose genotype pages to fetch (omit for orientation only)')
    sg_parser.add_argument('--cache-only', action='store_true', help='do not fetch pages missing from the cache')
    sg_parser.add_argument('--limit', type=int, default=None)

    ram_parser = subparsers.add_parser('refresh-allele-matches',
                                       help='Rebuild user_allele_matches (GWAS risk copies, SNPedia genotype, PharmGKB genotype text)')
    ram_parser.add_argument('--email', default=None)
    ram_parser.add_argument('--all', action='store_true', help='every user with variants')

    # import-pharmgkb command
    pharmgkb_parser = subparsers.add_parser('import-pharmgkb',
                                             help='Import PharmGKB drug-gene annotations')
    pharmgkb_parser.add_argument('--force', action='store_true',
                                 help='Force re-download and re-import')

    # import-gwas command
    gwas_parser = subparsers.add_parser('import-gwas',
                                         help='Import GWAS Catalog trait associations')
    gwas_parser.add_argument('--force', action='store_true',
                             help='Force re-download and re-import')

    # import-clingen command
    clingen_parser = subparsers.add_parser('import-clingen',
                                           help='Import ClinGen expert-curated gene and variant data')
    clingen_parser.add_argument('--force', action='store_true',
                                help='Force re-download and re-import')

    # import-supplements command
    supplements_parser = subparsers.add_parser('import-supplements',
                                                help='Import supplement catalog from DSLD and openFDA')

    # assertion-sites / import-depth / apoe
    sites_parser = subparsers.add_parser('assertion-sites',
                                         help='Export the sites negative statements rest on, as a BED')
    sites_parser.add_argument('--out', help='Output BED path (default assertion-sites.bed)')
    depth_parser = subparsers.add_parser('import-depth',
                                         help='Import samtools depth / mosdepth output for one person')
    depth_parser.add_argument('--email', required=True)
    depth_parser.add_argument('path')
    depth_parser.add_argument('--all-sites', action='store_true',
                              help='Store every row, not only the assertion sites')
    bd_parser = subparsers.add_parser(
        'bundle-depth',
        help="Backfill a .genome bundle's gVCF block depth for a loaded genome (HUD-321)")
    bd_parser.add_argument('action', choices=('export-sites', 'extract', 'load', 'run'))
    bd_parser.add_argument('bundle', nargs='?', help='bundle directory or archive (extract, run)')
    bd_parser.add_argument('--user-id', type=int, help='whose genome (load, run)')
    bd_parser.add_argument('--sites', help='sites file from export-sites (extract)')
    bd_parser.add_argument('--out', help='output path (export-sites; default sites.tsv.gz)')
    bd_parser.add_argument('--out-dir', help='output directory (extract)')
    bd_parser.add_argument('--dir', help='directory written by extract (load)')
    bd_parser.add_argument('--with-quality', action='store_true',
                           help='also write call confidence / origin / allele balance to variants '
                                '(only calls that are not plain high-confidence observed)')
    bd_parser.add_argument('--no-quality', action='store_true', help='extract: skip the quality file')
    bd_parser.add_argument('--no-verify', action='store_true', help='skip manifest hash checks')
    bd_parser.add_argument('--dry-run', action='store_true', help='load/run: count, write nothing')
    apoe_parser = subparsers.add_parser('apoe', help='Call the APOE diplotype for one person')
    apoe_parser.add_argument('--email', required=True)

    qc_parser = subparsers.add_parser('genome-qc', help='Genotype QC report for a loaded genome')
    qc_parser.add_argument('--email', required=True)
    qc_parser.add_argument('--vcf', help='The VCF the genome was loaded from, for header facts')
    qc_parser.add_argument('--platform', default='wgs', choices=['wgs', 'array'])
    subparsers.add_parser('clinvar-clean', help="Remove ClinVar rows with '-' significance or ref = alt")
    dbsnp_parser = subparsers.add_parser('import-dbsnp-merged', help='Load dbSNP merged rsIDs')
    dbsnp_parser.add_argument('--path')
    dbsnp_parser.add_argument('--release')
    bio_parser = subparsers.add_parser('biomarkers-canonicalize', help='Rewrite lab results to canonical names/units (idempotent)')
    bio_parser.add_argument('--revert', action='store_true', help='Restore the labs\' own names, units and values')
    wgs_parser = subparsers.add_parser('wgs-stages', help='Run the WGS-only analyses stage')
    wgs_parser.add_argument('--email', required=True)
    ar_parser = subparsers.add_parser('absolute-risk', help='Run the absolute-risk stage')
    ar_parser.add_argument('--email', required=True)
    ar_parser.add_argument('--region', default='UK')
    pp_parser = subparsers.add_parser('prior-phenotype', help='Evaluate genetic priors against observed measures')
    pp_parser.add_argument('--email')
    pp_parser.add_argument('--all', action='store_true')
    pgs_pull = subparsers.add_parser('pgs-catalog-pull', help='Pull the PGS Catalog into pgs_catalog_scores')
    pgs_pull.add_argument('--vendored', action='store_true', help='Load the vendored snapshot instead of the API')
    pgs_pull.add_argument('--path', help='A specific snapshot file')
    pgs_pull.add_argument('--save', action='store_true', help='Vendor the pulled snapshot under backend/data/pgs_catalog')
    pgs_sel = subparsers.add_parser('pgs-selection', help='Show or export the rule-selected PGS panel')
    pgs_sel.add_argument('--ids-out', help='Write the selected ids, one per line')
    pgs_sel.add_argument('--verbose', action='store_true')
    pgs_imp = subparsers.add_parser('pgs-import', help='Import a pgsc_calc results tree into prs_scores')
    pgs_imp.add_argument('--email', required=True)
    pgs_imp.add_argument('--dir', required=True, help='Directory holding batch*/<sampleset>/score/aggregated_scores.txt.gz')
    pgs_imp.add_argument('--sample', help='IID to import when the file has several')
    pgs_imp.add_argument('--reason')
    prs_parser = subparsers.add_parser('prs-stage', help='Run the PRS pipeline stage')
    prs_parser.add_argument('--email')
    prs_parser.add_argument('--all', action='store_true')
    prs_parser.add_argument('--force', action='store_true')
    prs_parser.add_argument('--reason')
    subparsers.add_parser('retier', help='Re-tier annotations and insights by rule')
    audit_parser = subparsers.add_parser('audit-actions', help='Dismiss open actions from non-T1 insights')
    audit_parser.add_argument('--email', required=True)

    # status command
    status_parser = subparsers.add_parser('status', help='Show pipeline status')

    # oura-auth command
    oura_auth_parser = subparsers.add_parser('oura-auth',
                                              help='Authorize with Oura Ring API')
    oura_auth_parser.add_argument('--force', action='store_true',
                                  help='Force re-authorization')

    # oura-sync command
    oura_sync_parser = subparsers.add_parser('oura-sync',
                                              help='Sync Oura Ring data')
    oura_sync_parser.add_argument('--days', type=int,
                                  help='Number of days to sync (default: incremental)')
    oura_sync_parser.add_argument('--full', action='store_true',
                                  help='Full historical sync (may take a while)')

    # oura-status command
    oura_status_parser = subparsers.add_parser('oura-status',
                                                help='Show Oura data status')

    args = parser.parse_args()

    if args.command == 'init':
        cmd_init(args)
    elif args.command == 'parse-vcf':
        cmd_parse_vcf(args)
    elif args.command == 'fetch-snpedia':
        cmd_fetch_snpedia(args)
    elif args.command == 'import-clinvar':
        cmd_import_clinvar(args)
    elif args.command == 'clinvar-decoys':
        cmd_clinvar_decoys(args)
    elif args.command == 'snpedia-genotypes':
        cmd_snpedia_genotypes(args)
    elif args.command == 'refresh-allele-matches':
        cmd_refresh_allele_matches(args)
    elif args.command == 'import-pharmgkb':
        cmd_import_pharmgkb(args)
    elif args.command == 'import-gwas':
        cmd_import_gwas(args)
    elif args.command == 'import-alphamissense':
        cmd_import_alphamissense(args)
    elif args.command == 'import-gnomad':
        cmd_import_gnomad(args)
    elif args.command == 'import-gencode':
        cmd_import_gencode(args)
    elif args.command == 'import-alphagenome':
        cmd_import_alphagenome(args)
    elif args.command == 'import-clingen':
        cmd_import_clingen(args)
    elif args.command == 'import-supplements':
        cmd_import_supplements(args)
    elif args.command == 'assertion-sites':
        cmd_assertion_sites(args)
    elif args.command == 'import-depth':
        cmd_import_depth(args)
    elif args.command == 'bundle-depth':
        cmd_bundle_depth(args)
    elif args.command == 'apoe':
        cmd_apoe(args)
    elif args.command == 'genome-qc':
        cmd_genome_qc(args)
    elif args.command == 'clinvar-clean':
        cmd_clinvar_clean(args)
    elif args.command == 'import-dbsnp-merged':
        cmd_import_dbsnp_merged(args)
    elif args.command == 'biomarkers-canonicalize':
        cmd_biomarkers(args)
    elif args.command == 'wgs-stages':
        cmd_wgs_stages(args)
    elif args.command == 'absolute-risk':
        cmd_absolute_risk(args)
    elif args.command == 'prior-phenotype':
        cmd_prior_phenotype(args)
    elif args.command == 'pgs-catalog-pull':
        cmd_pgs_catalog_pull(args)
    elif args.command == 'pgs-selection':
        cmd_pgs_selection(args)
    elif args.command == 'pgs-import':
        cmd_pgs_import(args)
    elif args.command == 'prs-stage':
        cmd_prs_stage(args)
    elif args.command == 'retier':
        cmd_retier(args)
    elif args.command == 'audit-actions':
        cmd_audit_actions(args)
    elif args.command == 'status':
        cmd_status(args)
    elif args.command == 'oura-auth':
        cmd_oura_auth(args)
    elif args.command == 'oura-sync':
        cmd_oura_sync(args)
    elif args.command == 'oura-status':
        cmd_oura_status(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == '__main__':
    import backend.db_owner  # noqa: F401  (the schema owner: before anything opens the pool)
    main()
