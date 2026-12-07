"""ADXARIO remote MCP asset helper. Searches Poly Haven and optionally Sketchfab.

This service downloads only assets exposed by the supported provider APIs. It does
not scrape protected pages or bypass provider access controls.
"""
import os, re, json, mimetypes
from pathlib import Path
from urllib.parse import urlparse, urlencode
import httpx
from mcp.server.fastmcp import FastMCP

APP_NAME = "adxario-asset-library"
ASSET_DIR = Path(os.getenv("ASSET_DIR", "./asset-storage")).resolve()
ASSET_DIR.mkdir(parents=True, exist_ok=True)
SKETCHFAB_TOKEN = os.getenv("SKETCHFAB_API_TOKEN", "").strip()
MAX_DOWNLOAD_MB = int(os.getenv("MAX_DOWNLOAD_MB", "300"))

mcp = FastMCP(APP_NAME, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
BASE = "https://api.polyhaven.com"

def safe_name(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9._-]+", "_", value).strip("._")
    return value[:100] or "asset"

def category_dir(category: str) -> Path:
    allowed = {"models", "textures", "hdris", "other"}
    cat = category.lower() if category.lower() in allowed else "other"
    p = ASSET_DIR / cat; p.mkdir(parents=True, exist_ok=True); return p

def get_json(url: str, headers=None):
    with httpx.Client(timeout=45, follow_redirects=True, headers=headers) as c:
        r = c.get(url); r.raise_for_status(); return r.json()

@mcp.tool()
def search_polyhaven_assets(query: str, asset_type: str = "all", limit: int = 12) -> dict:
    """Search Poly Haven's public catalog for models, textures or HDRIs. Returns IDs and provider pages."""
    q = query.lower().strip()
    if not q: return {"error": "Enter a search term."}
    types = {"models": "models", "textures": "textures", "hdris": "hdris", "all": "all"}
    t = types.get(asset_type.lower(), "all")
    catalog = get_json(f"{BASE}/assets?t={t}")
    matches=[]
    for aid, meta in catalog.items():
        hay = " ".join([str(aid), str(meta.get("name", "")), str(meta.get("categories", ""))]).lower()
        if all(word in hay for word in q.split()):
            matches.append({"id": aid, "name": meta.get("name", aid), "type": meta.get("type"), "categories": meta.get("categories", []), "source_url": f"https://polyhaven.com/a/{aid}", "license": "CC0 (verify provider page for current terms)"})
        if len(matches) >= max(1, min(limit, 30)): break
    return {"provider": "Poly Haven", "query": query, "results": matches, "note": "Catalog search is keyword-based; open the source page to inspect previews and available formats."}

@mcp.tool()
def get_polyhaven_asset_files(asset_id: str) -> dict:
    """Inspect available downloadable files for a Poly Haven asset before downloading."""
    aid=safe_name(asset_id)
    info=get_json(f"{BASE}/info/{aid}")
    files=get_json(f"{BASE}/files/{aid}")
    return {"id": aid, "name": info.get("name", aid), "source_url": f"https://polyhaven.com/a/{aid}", "license": "CC0; confirm on provider page", "files": files}

@mcp.tool()
def download_polyhaven_asset(asset_id: str, file_key: str, category: str = "other") -> dict:
    """Download one exact file entry from Poly Haven's official files API into the server asset folder."""
    aid=safe_name(asset_id); files=get_json(f"{BASE}/files/{aid}")
    node=files
    for part in file_key.split("."):
        if not isinstance(node, dict) or part not in node: return {"error": "file_key not found; call get_polyhaven_asset_files first."}
        node=node[part]
    if not isinstance(node, dict) or not node.get("url"): return {"error": "Selected entry does not contain a direct download URL."}
    url=node["url"]; parsed=urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {"dl.polyhaven.org", "polyhaven.com", "api.polyhaven.com"}: return {"error": "Refusing unexpected download host."}
    filename=safe_name(node.get("name") or Path(parsed.path).name or f"{aid}.bin")
    dest=category_dir(category)/f"{aid}_{filename}"
    total=0
    with httpx.stream("GET", url, timeout=120, follow_redirects=True) as r:
        r.raise_for_status()
        final_host=urlparse(str(r.url)).hostname
        if final_host not in {"dl.polyhaven.org", "polyhaven.com"}: return {"error": "Unexpected redirected download host."}
        with dest.open("wb") as f:
            for chunk in r.iter_bytes(1024*1024):
                total += len(chunk)
                if total > MAX_DOWNLOAD_MB*1024*1024:
                    f.close(); dest.unlink(missing_ok=True); return {"error": f"Download exceeds {MAX_DOWNLOAD_MB} MB limit."}
                f.write(chunk)
    if total == 0: dest.unlink(missing_ok=True); return {"error": "Downloaded file is empty."}
    manifest=ASSET_DIR/"asset-manifest.json"
    data=json.loads(manifest.read_text()) if manifest.exists() else []
    data.append({"id": aid, "file": str(dest.relative_to(ASSET_DIR)), "bytes": total, "source_url": f"https://polyhaven.com/a/{aid}", "license": "CC0; confirm current provider terms", "file_key": file_key})
    manifest.write_text(json.dumps(data, indent=2))
    return {"downloaded": True, "path": str(dest), "bytes": total, "manifest": str(manifest)}

@mcp.tool()
def search_sketchfab_models(query: str, downloadable: bool = True, limit: int = 10) -> dict:
    """Search Sketchfab models. Requires SKETCHFAB_API_TOKEN; returns source/license metadata, not an automatic download."""
    if not SKETCHFAB_TOKEN:
        return {"error": "Sketchfab API token is not configured on this MCP server.", "next_step": "Set SKETCHFAB_API_TOKEN in the server environment. You can still browse https://sketchfab.com/search?q=" + query.replace(" ", "%20"), "warning": "Only download models whose creator has enabled downloads and whose license permits your intended use."}
    params={"q": query, "type": "models", "downloadable": "true" if downloadable else "false", "count": max(1,min(limit,24)), "sort_by": "relevance"}
    data=get_json("https://api.sketchfab.com/v3/search?" + urlencode(params), {"Authorization": f"Token {SKETCHFAB_TOKEN}"})
    results=[]
    for item in data.get("results", []):
        results.append({"name": item.get("name"), "uid": item.get("uid"), "source_url": item.get("viewerUrl"), "license": item.get("license", {}).get("label"), "downloadable": item.get("isDownloadable"), "creator": (item.get("user") or {}).get("displayName")})
    return {"provider": "Sketchfab", "results": results, "note": "Inspect each model's license and download terms. This tool does not download Sketchfab files."}

@mcp.tool()
def list_asset_storage() -> dict:
    """List files currently stored in the configured asset directory."""
    items=[]
    for p in ASSET_DIR.rglob('*'):
        if p.is_file(): items.append({"path": str(p.relative_to(ASSET_DIR)), "bytes": p.stat().st_size})
    return {"asset_directory": str(ASSET_DIR), "files": items, "manifest": str(ASSET_DIR/"asset-manifest.json")}

if __name__ == "__main__":
    mcp.run(transport="streamable-http")
