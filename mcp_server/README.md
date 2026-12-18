# FullDNA MCP Server

An MCP (Model Context Protocol) server that allows Claude to directly query your DNA database.

## What is MCP?

MCP (Model Context Protocol) is a standard that allows AI assistants like Claude to interact with external tools and data sources. With this MCP server, you can ask Claude natural language questions about your genetic data and get answers directly from your database.

## Setup

### Prerequisites

- [uv](https://docs.astral.sh/uv/) - Fast Python package manager
- Claude Code CLI or Claude Desktop

### Installation

1. Install uv if you haven't already:
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. The MCP server is already configured. To verify:
   ```bash
   cat ~/.claude/mcp.json
   ```

   You should see:
   ```json
   {
     "mcpServers": {
       "fulldna": {
         "command": "uv",
         "args": ["run", "--script", "/path/to/autome/mcp_server/dna_server.py"]
       }
     }
   }
   ```

3. Restart Claude Code to activate the MCP server.

### For Claude Desktop

Add to your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "fulldna": {
      "command": "uv",
      "args": ["run", "--script", "/path/to/autome/mcp_server/dna_server.py"]
    }
  }
}
```

## Available Tools

Once configured, Claude has access to these tools:

### `query_variant`
Look up a specific variant by rsID.
```
"What can you tell me about rs1234567?"
```

### `search_variants`
Search for variants by rsID, gene name, or trait/phenotype.
```
"Search for variants related to APOE"
"Find variants associated with caffeine"
```

### `get_pathogenic_variants`
Get all pathogenic and likely pathogenic variants from ClinVar.
```
"What pathogenic variants do I have?"
"Show me my clinically significant variants"
```

### `get_drug_interactions`
Get pharmacogenomic drug interactions from PharmGKB.
```
"How might my genetics affect warfarin?"
"What drug interactions should I be aware of?"
"Show me CYP2D6 drug interactions"
```

### `get_trait_associations`
Get GWAS trait associations for diseases and traits.
```
"What variants do I have related to diabetes?"
"Show me heart disease associations"
```

### `get_high_magnitude_variants`
Get high-importance variants from SNPedia by magnitude score.
```
"What are my most significant SNPedia findings?"
"Show me variants with magnitude 4 or higher"
```

### `run_sql_query`
Run custom read-only SQL queries against the database.
```
"How many homozygous variants do I have?"
"Count variants by chromosome"
```

### `get_database_stats`
Get summary statistics about the database.
```
"Give me an overview of my DNA data"
```

## Example Conversations

### Finding Drug Interactions
> **You:** Do I have any genetic variants that affect how I metabolize medications?
>
> **Claude:** Let me check your pharmacogenomic data... *[uses get_drug_interactions]*
>
> You have several variants that may affect drug metabolism, including rs1234567 in CYP2D6 which is associated with altered metabolism of codeine, tramadol, and several antidepressants...

### Checking Disease Risk
> **You:** What does my DNA say about heart disease risk?
>
> **Claude:** I'll search for cardiovascular-related variants... *[uses get_trait_associations]*
>
> I found 15 variants associated with cardiovascular traits. The most significant is rs10757278 near CDKN2A/B, which has been linked to coronary artery disease in multiple studies...

### Custom Queries
> **You:** How many of my variants are on chromosome 1?
>
> **Claude:** *[uses run_sql_query]*
>
> You have 423,847 variants on chromosome 1, which is about 8.4% of your total variants.

## Database Schema

The MCP server queries these tables:

- **variants** - Your genetic variants (chrom, pos, rsid, genotype, zygosity)
- **snpedia_annotations** - SNPedia annotations (magnitude, repute, summary)
- **clinvar_annotations** - ClinVar clinical data (significance, phenotype, gene)
- **pharmgkb_annotations** - Drug interactions (gene, drug, evidence level)
- **gwas_annotations** - Trait associations (trait, p-value, odds ratio)

## Troubleshooting

### MCP server not connecting
1. Verify the config file exists: `cat ~/.claude/mcp.json`
2. Check that uv is installed: `which uv`
3. Restart Claude Code completely

### Database not found
Ensure the database exists at `PostgreSQL (DATABASE_URL)`

### Permission errors
The MCP server only allows SELECT queries for safety. INSERT, UPDATE, DELETE, and other modifying operations are blocked.

## Security Notes

- The MCP server runs locally and only accesses your local database
- All queries are read-only (no data modification allowed)
- No data is sent to external servers beyond Claude's normal operation
