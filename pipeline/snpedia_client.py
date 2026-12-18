"""SNPedia API client for fetching genetic annotations."""

import json
import re
import time
import sqlite3
from pathlib import Path
from typing import Optional, Dict, Any, List, Set, Generator
from tqdm import tqdm
import requests

from .database import get_connection

SNPEDIA_API_URL = "https://bots.snpedia.com/api.php"
# Use /data/cache for persistence on Fly.io, fall back to local for development
_data_dir = Path("/data")
if _data_dir.exists() and _data_dir.is_dir():
    CACHE_DIR = _data_dir / "cache"
else:
    CACHE_DIR = Path(__file__).parent.parent / "data" / "cache"


class SNPediaClient:
    """Client for fetching data from SNPedia's MediaWiki API with local caching."""

    def __init__(self, rate_limit: float = 0.5, use_cache: bool = True):
        """
        Initialize SNPedia client.

        Args:
            rate_limit: Minimum seconds between requests (default 0.5 = 2 req/sec)
            use_cache: Whether to use local cache for page content
        """
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'FullDNA Browser/1.0 (DNA analysis tool)'
        })
        self.rate_limit = rate_limit
        self.last_request = 0
        self.use_cache = use_cache
        self._cache_conn = None

    def _get_cache_conn(self) -> sqlite3.Connection:
        """Get or create cache database connection."""
        if self._cache_conn is None:
            cache_db = CACHE_DIR / "snpedia_pages.db"
            cache_db.parent.mkdir(parents=True, exist_ok=True)
            self._cache_conn = sqlite3.connect(cache_db)
            self._cache_conn.execute("""
                CREATE TABLE IF NOT EXISTS page_cache (
                    title TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    fetched_at TEXT DEFAULT (datetime('now'))
                )
            """)
            self._cache_conn.commit()
        return self._cache_conn

    def _get_cached_pages(self, titles: List[str]) -> Dict[str, str]:
        """Get pages from cache."""
        if not self.use_cache or not titles:
            return {}
        conn = self._get_cache_conn()
        placeholders = ','.join('?' * len(titles))
        cursor = conn.execute(
            f"SELECT title, content FROM page_cache WHERE title IN ({placeholders})",
            [t.lower() for t in titles]
        )
        return {row[0]: row[1] for row in cursor}

    def _cache_pages(self, pages: Dict[str, str]):
        """Store pages in cache."""
        if not self.use_cache or not pages:
            return
        conn = self._get_cache_conn()
        conn.executemany(
            "INSERT OR REPLACE INTO page_cache (title, content) VALUES (?, ?)",
            [(title.lower(), content) for title, content in pages.items()]
        )
        conn.commit()

    def _rate_limit_wait(self):
        """Wait if necessary to respect rate limit."""
        elapsed = time.time() - self.last_request
        if elapsed < self.rate_limit:
            time.sleep(self.rate_limit - elapsed)
        self.last_request = time.time()

    def _make_request(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Make a rate-limited request to SNPedia API."""
        self._rate_limit_wait()

        params['format'] = 'json'
        try:
            response = self.session.get(SNPEDIA_API_URL, params=params, timeout=30)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            print(f"Request error: {e}")
            return {}

    def get_all_snp_rsids(self) -> Generator[str, None, None]:
        """
        Iterate through all rsIDs in SNPedia's Is_a_snp category.

        Yields:
            rsID strings (e.g., 'Rs1234')
        """
        params = {
            'action': 'query',
            'list': 'categorymembers',
            'cmtitle': 'Category:Is_a_snp',
            'cmlimit': 500,
        }

        while True:
            data = self._make_request(params)

            if 'query' not in data:
                break

            for member in data['query'].get('categorymembers', []):
                title = member.get('title', '')
                # Normalize to lowercase rs format
                if title.lower().startswith('rs'):
                    yield title.lower()

            if 'continue' not in data:
                break
            params['cmcontinue'] = data['continue']['cmcontinue']

    def get_snp_page_content(self, rsid: str) -> Optional[str]:
        """Fetch the raw wiki page content for an rsID."""
        params = {
            'action': 'query',
            'titles': rsid.capitalize(),  # SNPedia uses Rs1234 format
            'prop': 'revisions',
            'rvprop': 'content',
        }

        data = self._make_request(params)

        if 'query' not in data:
            return None

        pages = data['query'].get('pages', {})
        for page_id, page in pages.items():
            if page_id == '-1':  # Page doesn't exist
                return None
            revisions = page.get('revisions', [])
            if revisions:
                return revisions[0].get('*', '')

        return None

    def get_snp_pages_batch(self, rsids: List[str]) -> Dict[str, str]:
        """
        Fetch multiple SNP pages in a single request (up to 50).
        Uses local cache to avoid re-downloading.

        Args:
            rsids: List of rsIDs to fetch

        Returns:
            Dict mapping rsid -> page content
        """
        if not rsids:
            return {}

        rsids = rsids[:50]  # MediaWiki API limit

        # Check cache first
        cached = self._get_cached_pages(rsids)
        results = dict(cached)

        # Find which rsids we still need to fetch
        needed = [r for r in rsids if r.lower() not in cached]

        if not needed:
            return results

        # Fetch from API
        titles = '|'.join(rsid.capitalize() for rsid in needed)

        params = {
            'action': 'query',
            'titles': titles,
            'prop': 'revisions',
            'rvprop': 'content',
        }

        data = self._make_request(params)

        if 'query' not in data:
            return results

        fetched = {}
        pages = data['query'].get('pages', {})
        for page_id, page in pages.items():
            if page_id == '-1':
                continue
            title = page.get('title', '').lower()
            revisions = page.get('revisions', [])
            if revisions:
                content = revisions[0].get('*', '')
                if content:
                    fetched[title] = content
                    results[title] = content

        # Cache the newly fetched pages
        self._cache_pages(fetched)

        return results

    def fetch_snp_details_batch(self, rsids: List[str]) -> List[Dict[str, Any]]:
        """
        Fetch and parse details for multiple rsIDs in a single request.

        Args:
            rsids: List of rsIDs to fetch (max 50)

        Returns:
            List of parsed SNP data dicts
        """
        contents = self.get_snp_pages_batch(rsids)

        results = []
        for rsid, content in contents.items():
            data = self.parse_snp_page(content)
            data['rsid'] = rsid.lower()
            results.append(data)

        return results

    def parse_snp_page(self, content: str) -> Dict[str, Any]:
        """
        Parse SNPedia wiki markup to extract structured data from main rsID page.

        Note: Main rsID pages contain gene/chromosome/summary info.
        Magnitude/repute are on genotype-specific pages like Rs1234(A;G).

        Returns:
            Dict with summary, gene, chromosome, genotypes, etc.
        """
        result = {
            'magnitude': None,
            'repute': None,
            'summary': None,
            'gene': None,
            'chromosome': None,
            'position': None,
            'categories': [],
            'genotypes': [],  # Available genotypes like (A;A), (A;G), (G;G)
            'orientation': None,
            'reference_allele': None,
        }

        if not content:
            return result

        # Search the entire content for key-value pairs (not just within template)
        # since templates can be complex and nested

        # Extract gene
        gene_match = re.search(r'\|[Gg]ene\s*=\s*([A-Za-z0-9_-]+)', content)
        if gene_match:
            result['gene'] = gene_match.group(1)

        # Extract chromosome
        chr_match = re.search(r'\|[Cc]hromosome\s*=\s*(\w+)', content)
        if chr_match:
            result['chromosome'] = chr_match.group(1)

        # Extract position
        pos_match = re.search(r'\|[Pp]osition\s*=\s*(\d+)', content)
        if pos_match:
            try:
                result['position'] = int(pos_match.group(1))
            except ValueError:
                pass

        # Extract summary from template
        sum_match = re.search(r'\|[Ss]ummary\s*=\s*([^\n|}{]+)', content)
        if sum_match:
            result['summary'] = sum_match.group(1).strip()

        # Extract genotypes (geno1, geno2, geno3 — and geno10 onward on the
        # multi-allelic pages, which `\d` alone did not reach).
        geno_matches = re.findall(r'\|geno\d+\s*=\s*\(([^)]+)\)', content)
        result['genotypes'] = [f"({g})" for g in geno_matches]

        # An rsID page rarely carries a magnitude or repute of its own;
        # when it does, that is the SNP's, not a genotype's, and is kept.
        mag_match = re.search(r'\|[Mm]agnitude\s*=\s*([\d.]+)', content)
        if mag_match:
            try:
                result['magnitude'] = float(mag_match.group(1))
            except ValueError:
                pass
        rep_match = re.search(r'\|[Rr]epute\s*=\s*([A-Za-z]+)', content)
        if rep_match and rep_match.group(1).lower() in ('good', 'bad', 'neutral'):
            result['repute'] = rep_match.group(1).lower()

        # The strand the page's letters are written on. A third of SNPedia's
        # pages are minus-oriented: their (A;G) is the reference strand's
        # (T;C). StabilizedOrientation is the authoritative field; Orientation
        # is the older one and agrees in practice.
        ori = re.search(r'\|\s*StabilizedOrientation\s*=\s*(plus|minus)', content, re.I) \
            or re.search(r'\|\s*Orientation\s*=\s*(plus|minus)', content, re.I)
        result['orientation'] = ori.group(1).lower() if ori else None
        ref_match = re.search(r'\|\s*ReferenceAllele\s*=\s*([ACGT]+)', content, re.I)
        result['reference_allele'] = ref_match.group(1).upper() if ref_match else None

        # Parse categories from [[Category:...]]
        cat_matches = re.findall(r'\[\[Category:([^\]]+)\]\]', content)
        result['categories'] = [c.strip() for c in cat_matches if c.strip()]

        return result

    def parse_genotype_page(self, content: str) -> Dict[str, Any]:
        """Parse a genotype-specific page like Rs1234(A;G)."""
        result = {
            'magnitude': None,
            'repute': None,
            'summary': None,
        }

        if not content:
            return result

        # Search entire content for fields (templates can be complex)
        mag_match = re.search(r'\|[Mm]agnitude\s*=\s*([\d.]+)', content)
        if mag_match:
            try:
                result['magnitude'] = float(mag_match.group(1))
            except ValueError:
                pass

        rep_match = re.search(r'\|[Rr]epute\s*=\s*([A-Za-z]+)', content)
        if rep_match:
            repute = rep_match.group(1).lower()
            if repute in ('good', 'bad', 'neutral'):
                result['repute'] = repute

        sum_match = re.search(r'\|[Ss]ummary\s*=\s*([^\n|}{]+)', content)
        if sum_match:
            result['summary'] = sum_match.group(1).strip()

        return result

    def get_genotype_page_title(self, rsid: str, genotype: str) -> str:
        """
        Convert rsid and genotype to SNPedia page title format.

        Args:
            rsid: e.g., 'rs1800497'
            genotype: e.g., '0/1' or '1/1' (VCF format)

        Returns:
            Page title like 'Rs1800497(C;T)'
        """
        # This will be filled in with actual alleles when we fetch
        return f"{rsid.capitalize()}{genotype}"

    def fetch_genotype_pages_batch(self, page_titles: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Fetch and parse multiple genotype pages in a single request.
        Uses local cache to avoid re-downloading.

        Args:
            page_titles: List of page titles like 'Rs1234(A;G)'

        Returns:
            Dict mapping page_title -> parsed genotype data
        """
        if not page_titles:
            return {}

        page_titles = page_titles[:50]  # MediaWiki API limit

        # Check cache first
        cached = self._get_cached_pages(page_titles)
        results = {}
        for title, content in cached.items():
            parsed = self.parse_genotype_page(content)
            results[title] = parsed

        # Find which pages we still need to fetch
        needed = [t for t in page_titles if t.lower() not in cached]

        if not needed:
            return results

        # Fetch from API
        titles = '|'.join(needed)

        params = {
            'action': 'query',
            'titles': titles,
            'prop': 'revisions',
            'rvprop': 'content',
        }

        data = self._make_request(params)

        if 'query' not in data:
            return results

        fetched = {}
        pages = data['query'].get('pages', {})
        for page_id, page in pages.items():
            if page_id == '-1':
                continue
            title = page.get('title', '')
            revisions = page.get('revisions', [])
            if revisions:
                content = revisions[0].get('*', '')
                if content:
                    fetched[title] = content
                    parsed = self.parse_genotype_page(content)
                    results[title.lower()] = parsed

        # Cache the newly fetched pages
        self._cache_pages(fetched)

        return results

    def fetch_snp_details(self, rsid: str) -> Optional[Dict[str, Any]]:
        """
        Fetch and parse full details for an rsID.

        Returns:
            Dict with all parsed SNP data, or None if not found
        """
        content = self.get_snp_page_content(rsid)
        if not content:
            return None

        data = self.parse_snp_page(content)
        data['rsid'] = rsid.lower()

        return data


def fetch_snpedia_catalog(force_refresh: bool = False) -> Set[str]:
    """
    Fetch or load cached catalog of all SNPedia rsIDs.

    Returns:
        Set of rsIDs in SNPedia
    """
    import traceback

    def log(msg):
        print(f"[SNPedia Catalog] {msg}", flush=True)

    log("Starting catalog fetch...")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "snpedia_catalog.json"
    log(f"Cache file: {cache_file}")

    if not force_refresh and not cache_file.exists():
        from backend.services import blob_store
        blob_store.hydrate_reference_file(cache_file, cache_file.name)

    # Use cached catalog if available and not forcing refresh
    if cache_file.exists() and not force_refresh:
        log(f"Loading SNPedia catalog from cache...")
        try:
            with open(cache_file, 'r') as f:
                catalog = json.load(f)
            log(f"Loaded {len(catalog):,} rsIDs from cache")
            return set(catalog)
        except Exception as e:
            log(f"ERROR loading cache: {e}")
            log(traceback.format_exc())
            # Fall through to fetch from API

    # Fetch from SNPedia
    log("Fetching SNPedia catalog from API (this may take a few minutes)...")
    try:
        client = SNPediaClient()
        catalog = []
        count = 0
        for rsid in client.get_all_snp_rsids():
            catalog.append(rsid)
            count += 1
            if count % 10000 == 0:
                log(f"  Fetched {count:,} rsIDs so far...")
        log(f"Fetched {len(catalog):,} total rsIDs from SNPedia API")
    except Exception as e:
        log(f"ERROR fetching from SNPedia API: {e}")
        log(traceback.format_exc())
        raise

    # Save to cache
    log("Saving catalog to cache...")
    try:
        with open(cache_file, 'w') as f:
            json.dump(catalog, f)
        from backend.services import blob_store
        blob_store.publish_reference_file(cache_file, cache_file.name)
        log("Cache saved successfully")
    except Exception as e:
        log(f"WARNING: Could not save cache: {e}")

    return set(catalog)


def genotype_to_snpedia_format(genotype: str, ref: str, alt: str, orientation: str = None) -> str:
    """
    The person's call written as SNPedia names its genotype pages: `(A;G)`,
    alleles sorted, on the page's strand. `orientation` is the page's
    `StabilizedOrientation`; when it is `minus` the letters are
    complemented first. Without it the forward strand is assumed, which is
    wrong for a third of pages — pass it.
    """
    from backend.services.alleles import letter_alleles, genotype_string
    letters = letter_alleles(genotype, ref, alt)
    if not letters or len(letters) not in (1, 2) or any(len(a) != 1 for a in letters):
        return None
    # A haploid call is named as the doubled genotype: Rs...(T;T).
    return genotype_string(letters, orientation, diploid=True)


def _users_with_variants(db_path: Optional[Path]) -> List[int]:
    conn = get_connection(db_path, optimize=True)
    try:
        return [int(r['user_id']) for r in conn.execute(
            "SELECT DISTINCT user_id FROM variants WHERE user_id IS NOT NULL ORDER BY user_id")]
    finally:
        conn.close()


def annotate_variants_from_snpedia(
    db_path: Optional[Path] = None,
    limit: Optional[int] = None,
    batch_size: int = 50,
    user_id: Optional[int] = None,
) -> int:
    """
    Fetch SNPedia's rsID pages for the variants a person carries, then
    their genotype pages.

    The rsID page is about the SNP — gene, position, orientation, the
    genotypes it lists, its own summary — and is stored once in
    snpedia_annotations whoever asked for it. Magnitude and repute are
    properties of a genotype page, not of the SNP: the first version
    fetched the caller's genotype page and wrote its values into the rsID
    row, where every other reader (and, in a multi-user database, every
    other person) then read them as if they were the SNP's. Genotype
    values now go only to genotype_annotations
    (pipeline/snpedia_genotypes.fetch_user_genotype_pages) and reach a
    person through user_allele_matches.

    Args:
        db_path: Path to database
        limit: Maximum number of SNPs to fetch (None = all)
        batch_size: Number of SNPs to fetch per request (max 50)
        user_id: whose variants to scan; None means every person with
            variants, each in turn

    Returns:
        Number of rsID annotations added
    """
    import traceback

    def log(msg):
        print(f"[SNPedia] {msg}", flush=True)

    log("=== STARTING SNPedia ANNOTATION ===")

    try:
        client = SNPediaClient(rate_limit=0.2)  # 5 req/sec with batching
        log("SNPediaClient initialized")

        # OPTIMIZATION: Get SNPedia catalog FIRST, then only query matching variants
        log("Fetching SNPedia catalog...")
        try:
            snpedia_rsids = fetch_snpedia_catalog()
            log(f"SNPedia catalog has {len(snpedia_rsids):,} rsIDs")
        except Exception as e:
            log(f"ERROR fetching SNPedia catalog: {e}")
            log(traceback.format_exc())
            raise

        # An rsID row exists once its page has been fetched. (It used to be
        # "has a magnitude", which re-fetched every page whose genotype page
        # was missing, on every run.)
        log("Checking already fetched annotations...")
        conn = get_connection(db_path, optimize=True)
        try:
            cursor = conn.execute("SELECT rsid FROM snpedia_annotations")
            already_fetched = {row['rsid'] for row in cursor}
            log(f"Already have {len(already_fetched):,} rsID annotations")
        finally:
            conn.close()

        to_fetch_set = snpedia_rsids - already_fetched
        log(f"Need to check {len(to_fetch_set):,} rsIDs from SNPedia catalog")

        user_ids = [int(user_id)] if user_id is not None else _users_with_variants(db_path)
        log(f"Scanning variants for {len(user_ids)} user(s): {user_ids}")

        # The person's rsIDs that SNPedia has a page for and we do not.
        seen: Set[str] = set()
        to_fetch: List[str] = []
        for uid in user_ids:
            conn = get_connection(db_path, optimize=True)
            try:
                cursor = conn.execute("""
                    SELECT DISTINCT LOWER(rsid) AS rsid
                    FROM variants
                    WHERE user_id = ? AND rsid IS NOT NULL
                      -- Calls that carry the ALT, as before arrays: a chip
                      -- writes a 0/0 row at every assayed site, and fetching
                      -- a page for each would be hours at the polite rate.
                      AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
                """, (uid,))
                row_count = 0
                for row in cursor:
                    row_count += 1
                    rsid = row['rsid']
                    if rsid in to_fetch_set and rsid not in seen:
                        seen.add(rsid)
                        to_fetch.append(rsid)
                log(f"  user {uid}: {row_count:,} rsIDs scanned, {len(to_fetch):,} to fetch so far")
            except Exception as e:
                log(f"ERROR loading variants for user {uid}: {e}")
                log(traceback.format_exc())
                raise
            finally:
                conn.close()

        log(f"Will fetch {len(to_fetch):,} new annotations")

        if limit:
            to_fetch = to_fetch[:limit]
            log(f"Limited to {len(to_fetch):,} annotations")
    except Exception as e:
        log(f"FATAL ERROR in setup phase: {e}")
        log(traceback.format_exc())
        raise

    added = 0
    if to_fetch:
        # Update processing status
        log("Updating processing status...")
        conn = get_connection(db_path, optimize=True)
        try:
            conn.execute("""
                INSERT INTO processing_status
                (task_name, status, progress_current, progress_total, started_at)
                VALUES ('snpedia_fetch', 'in_progress', 0, ?, NOW())
                ON CONFLICT (task_name) DO UPDATE SET
                    status = 'in_progress',
                    progress_current = 0,
                    progress_total = EXCLUDED.progress_total,
                    started_at = NOW()
            """, (len(to_fetch),))
            conn.commit()
        finally:
            conn.close()  # Release connection before HTTP requests

        insert_sql = """
            INSERT INTO snpedia_annotations
            (rsid, magnitude, repute, summary, chromosome, position, gene, categories, last_updated,
             orientation, reference_allele, genotypes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NOW(), ?, ?, ?)
            ON CONFLICT (rsid) DO UPDATE SET
                magnitude = EXCLUDED.magnitude,
                repute = EXCLUDED.repute,
                summary = EXCLUDED.summary,
                chromosome = EXCLUDED.chromosome,
                position = EXCLUDED.position,
                gene = EXCLUDED.gene,
                categories = EXCLUDED.categories,
                last_updated = NOW(),
                orientation = EXCLUDED.orientation,
                reference_allele = EXCLUDED.reference_allele,
                genotypes = EXCLUDED.genotypes
        """

        batch_size = min(batch_size, 50)  # MediaWiki API limit
        total_batches = (len(to_fetch) + batch_size - 1) // batch_size
        log(f"Will process {total_batches} batches of {batch_size}")

        with tqdm(total=len(to_fetch), desc="Fetching SNPedia") as pbar:
            for batch_idx in range(total_batches):
                start = batch_idx * batch_size
                end = min(start + batch_size, len(to_fetch))
                batch = to_fetch[start:end]

                try:
                    if batch_idx % 100 == 0:
                        log(f"Batch {batch_idx}/{total_batches}: Fetching main pages...")
                    main_pages = client.get_snp_pages_batch(batch)

                    batch_data = []
                    for rsid in batch:
                        main_data = client.parse_snp_page(main_pages[rsid]) if rsid in main_pages else {
                            'magnitude': None, 'repute': None, 'summary': None, 'gene': None,
                            'chromosome': None, 'position': None, 'categories': [],
                            'orientation': None, 'reference_allele': None, 'genotypes': []}
                        batch_data.append((
                            rsid,
                            main_data.get('magnitude'),
                            main_data.get('repute'),
                            main_data.get('summary'),
                            main_data.get('chromosome'),
                            main_data.get('position'),
                            main_data.get('gene'),
                            json.dumps(main_data.get('categories', [])),
                            # A fetched page with no orientation field is
                            # 'unknown', which the backfill then leaves alone.
                            main_data.get('orientation') or ('unknown' if rsid in main_pages else None),
                            main_data.get('reference_allele'),
                            json.dumps(main_data.get('genotypes', [])),
                        ))

                    if batch_idx % 100 == 0:
                        log(f"Batch {batch_idx}/{total_batches}: Writing to database...")
                    conn = get_connection(db_path, optimize=True)
                    try:
                        conn.executemany(insert_sql, batch_data)
                        added += len(batch_data)
                        conn.execute("""
                            UPDATE processing_status
                            SET progress_current = ?
                            WHERE task_name = 'snpedia_fetch'
                        """, (end,))
                        conn.commit()
                    finally:
                        conn.close()  # Release connection before next HTTP batch

                except Exception as e:
                    log(f"ERROR in batch {batch_idx}: {e}")
                    log(traceback.format_exc())
                    # Continue with next batch instead of failing completely
                    continue

                pbar.update(len(batch))

                if batch_idx > 0 and batch_idx % 100 == 0:
                    log(f"Progress: {added:,} annotations added so far")

        log(f"Marking complete with {added:,} annotations")
        conn = get_connection(db_path, optimize=True)
        try:
            conn.execute("""
                UPDATE processing_status
                SET status = 'completed', progress_current = ?, completed_at = NOW()
                WHERE task_name = 'snpedia_fetch'
            """, (len(to_fetch),))
            conn.commit()
        finally:
            conn.close()
    else:
        log("No new rsID pages to fetch")

    # The genotype pages: the person's own, on the page's strand, into
    # genotype_annotations. Per person, and never into the rsID row.
    from .snpedia_genotypes import fetch_user_genotype_pages
    for uid in user_ids:
        try:
            fetch_user_genotype_pages(uid, log=log, limit=limit)
        except Exception as e:
            log(f"ERROR fetching genotype pages for user {uid}: {e}")
            log(traceback.format_exc())

    log(f"=== COMPLETE: Added {added:,} SNPedia annotations ===")
    return added


