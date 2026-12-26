<#
.SYNOPSIS
  Adds a "Filter by file path or folder" box to Forge's Matching tab (Forge 0.34.0).
.DESCRIPTION
  Only suggestions whose file path contains the text are shown (capitals and / or \ do not matter), and each product's best score
  and tier then count only those files. Changes two files: app\api\routes\matching.py and app\frontend\assets\js\matching.js.
  Adds tests\integration\test_matching_path_filter.py if a tests folder exists. No migration, no new packages, version number unchanged.
  Every file it changes is first copied to <Project>\.patch-backup\matching-path-filter-<time>\. Nothing is written unless every
  change can be applied; a file that already has the change is skipped, so running it twice is harmless.
  Stop Forge before running it and start it again afterwards.
.PARAMETER Project   The Forge folder (the one that contains app\ and config\). Default: the current folder if it is one, else $HOME\Shared\forge-0.26.0\forge
.PARAMETER DryRun    Say what would change and change nothing.
.PARAMETER SkipTests Do not add the test file.
#>
[CmdletBinding()]
param(
  [string]$Project,
  [switch]$DryRun,
  [switch]$SkipTests
)
$ErrorActionPreference = 'Stop'
$enc = New-Object System.Text.UTF8Encoding($false)

if (-not $Project) {
  $here = (Get-Location).Path
  if (Test-Path -LiteralPath (Join-Path $here 'app\__init__.py')) { $Project = $here }
  else { $Project = Join-Path (Join-Path (Join-Path $HOME 'Shared') 'forge-0.26.0') 'forge' }
}
if (-not (Test-Path -LiteralPath (Join-Path $Project 'app\__init__.py'))) {
  throw "No Forge project at '$Project' (app\__init__.py not found). Run this from the Forge folder or pass -Project."
}
$Project = (Resolve-Path -LiteralPath $Project).Path
Write-Host "Forge project: $Project"

$o1 = @'
def queue(tier: Literal["any", "high", "review", "low"] = "any", q: str | None = None,
          page: int = Query(1, ge=1)
'@
$n1 = @'
def queue(tier: Literal["any", "high", "review", "low"] = "any", q: str | None = None, path: str | None = None,
          page: int = Query(1, ge=1)
'@

$o2 = @'
    best = (select(ProductAsset.product_id.label("pid"), func.max(ProductAsset.match_score).label("best"))
            .where(ProductAsset.status == "suggested").group_by(ProductAsset.product_id).subquery())
'@
$n2 = @'
    # Optional folder filter: only suggestions whose file path contains the text (any case, / or \\ alike).
    needle = (path or "").strip().replace("\\", "/").lower()
    path_hit = func.lower(func.replace(Asset.virtual_path, "\\", "/")).contains(needle, autoescape=True) if needle else None
    best_stmt = (select(ProductAsset.product_id.label("pid"), func.max(ProductAsset.match_score).label("best"))
                 .where(ProductAsset.status == "suggested"))
    if path_hit is not None:
        best_stmt = best_stmt.join(Asset, Asset.id == ProductAsset.asset_id).where(path_hit)
    best = best_stmt.group_by(ProductAsset.product_id).subquery()
'@

$o3 = @'
        for r in db.scalars(select(ProductAsset).where(ProductAsset.product_id.in_(pids), ProductAsset.status == "suggested")
                            .order_by(ProductAsset.match_score.desc(), ProductAsset.id)):
'@
$n3 = @'
        cand_stmt = select(ProductAsset).where(ProductAsset.product_id.in_(pids), ProductAsset.status == "suggested")
        if path_hit is not None:
            cand_stmt = cand_stmt.join(Asset, Asset.id == ProductAsset.asset_id).where(path_hit)
        for r in db.scalars(cand_stmt.order_by(ProductAsset.match_score.desc(), ProductAsset.id)):
'@

$o4 = @'
const matchState = { tier: "any", q: "", page: 1 };
'@
$n4 = @'
const matchState = { tier: "any", q: "", path: "", page: 1 };
'@

$o5 = @'
      <input id="m-q" placeholder="Filter by product title" value="${esc(matchState.q)}">
'@
$n5 = @'
      <input id="m-q" placeholder="Filter by product title" value="${esc(matchState.q)}">
      <input id="m-path" size="34" placeholder="Filter by file path or folder" title="Only suggestions whose file path contains this text. Capitals and / or \\ do not matter." value="${esc(matchState.path)}">
'@

$o6 = @'
  let t; document.getElementById("m-q").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { matchState.q = e.target.value; matchState.page = 1; loadQueue(); }, 250); };
'@
$n6 = @'
  let t; document.getElementById("m-q").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { matchState.q = e.target.value; matchState.page = 1; loadQueue(); }, 250); };
  let tp; document.getElementById("m-path").oninput = (e) => { clearTimeout(tp); tp = setTimeout(() => { matchState.path = e.target.value; matchState.page = 1; loadQueue(); }, 250); };
'@

$o7 = @'
  if (matchState.q) p.set("q", matchState.q);
'@
$n7 = @'
  if (matchState.q) p.set("q", matchState.q);
  if (matchState.path.trim()) p.set("path", matchState.path.trim());
'@

$o8 = @'
  if (!data.items.length) { box.innerHTML = `<div class="empty">Nothing to review here. Sync products, scan files, then press “Find matches”.</div>`; return; }
'@
$n8 = @'
  if (!data.items.length) { box.innerHTML = `<div class="empty">${matchState.path.trim() ? "No suggestions have a file under that path." : "Nothing to review here. Sync products, scan files, then press “Find matches”."}</div>`; return; }
'@

$t1 = @'
"""The matching queue can be limited to suggestions whose file path contains some text."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from app.main import create_app
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product


def _seed(s):
    s.execute(insert(Product), [dict(shopify_gid=f"gid://shopify/Product/{i}", title=t, status="ACTIVE", remote_state="present")
                                for i, t in ((1, "Cat keyring"), (2, "Dog keyring"))])
    paths = {"cat": r"D:\Models\Cats\Keyrings\cat.stl", "dog": "D:/Models/Dogs/dog.stl", "cat2": "D:/Models/Old/cat_v1.stl"}
    for k, p in paths.items():
        s.execute(insert(Asset), [dict(filename=p.replace("\\", "/").split("/")[-1], extension=".stl", category="mesh", physical_path=p,
                                       virtual_path=p, source_type="file", file_size=1, sha256=(k[0] * 64)[:64] if k != "cat2" else "c" * 63 + "2",
                                       availability_status="available", scan_status="indexed", hidden=False)])
    s.commit()
    pid = {p.title: p.id for p in s.scalars(select(Product))}
    aid = {a.virtual_path: a.id for a in s.scalars(select(Asset))}
    for title, path, score in (("Cat keyring", paths["cat"], 80), ("Cat keyring", paths["cat2"], 95), ("Dog keyring", paths["dog"], 85)):
        s.execute(insert(ProductAsset), [dict(product_id=pid[title], asset_id=aid[path], match_method="auto_score", match_score=score, status="suggested")])
    s.commit()


def test_path_filter(make_config, registry):
    with TestClient(create_app(make_config(), registry)) as api:
        with api.app.state.session_factory() as s:
            _seed(s)
        everything = api.get("/api/matching").json()
        assert everything["total"] == 2
        cat = next(i for i in everything["items"] if i["product"]["title"] == "Cat keyring")
        assert len(cat["candidates"]) == 2
        for needle in ("cats/keyrings", "CATS\\Keyrings", "  Cats  "):
            r = api.get("/api/matching", params={"path": needle}).json()
            assert r["total"] == 1, needle
            only = r["items"][0]
            assert only["product"]["title"] == "Cat keyring" and len(only["candidates"]) == 1
            assert only["best_score"] == 80 and only["candidates"][0]["asset"]["filename"] == "cat.stl"
        assert api.get("/api/matching", params={"path": "Models"}).json()["total"] == 2
        assert api.get("/api/matching", params={"path": "nothing here"}).json()["total"] == 0
        assert api.get("/api/matching", params={"path": "100%_"}).json()["total"] == 0
        assert api.get("/api/matching", params={"path": "Dogs", "tier": "review"}).json()["total"] == 1
        assert api.get("/api/matching", params={"path": "Dogs", "q": "cat"}).json()["total"] == 0
'@

$Edits = @(
  @{ Path = 'app\api\routes\matching.py'; Marker = 'path_hit'; Pairs = @(
      @{ Old = $o1; New = $n1 },
      @{ Old = $o2; New = $n2 },
      @{ Old = $o3; New = $n3 }
  ) },
  @{ Path = 'app\frontend\assets\js\matching.js'; Marker = 'm-path'; Pairs = @(
      @{ Old = $o4; New = $n4 },
      @{ Old = $o5; New = $n5 },
      @{ Old = $o6; New = $n6 },
      @{ Old = $o7; New = $n7 },
      @{ Old = $o8; New = $n8 }
  ) }
)

$todo = @()
foreach ($e in $Edits) {
  $file = Join-Path $Project $e.Path
  if (-not (Test-Path -LiteralPath $file)) { throw "Missing file: $($e.Path)" }
  $raw = [System.IO.File]::ReadAllText($file, $enc)
  $crlf = $raw.Contains("`r`n")
  $text = $raw -replace "`r`n", "`n"
  if ($text.Contains($e.Marker)) { Write-Host "Already done: $($e.Path)"; continue }
  foreach ($p in $e.Pairs) {
    $oldText = $p.Old -replace "`r`n", "`n"
    $newText = $p.New -replace "`r`n", "`n"
    $count = [regex]::Matches($text, [regex]::Escape($oldText)).Count
    if ($count -ne 1) {
      $first = ($oldText -split "`n")[0]
      throw "Cannot change $($e.Path): found $count place(s) for the text starting '$first' (expected 1). The file differs from 0.34.0; nothing was changed."
    }
    $text = $text.Replace($oldText, $newText)
  }
  if ($crlf) { $text = $text -replace "`n", "`r`n" }
  $todo += @{ Path = $e.Path; File = $file; Text = $text }
}

$testRel = 'tests\integration\test_matching_path_filter.py'
$testFile = Join-Path $Project $testRel
$addTest = (-not $SkipTests) -and (Test-Path -LiteralPath (Join-Path $Project 'tests\integration')) -and (-not (Test-Path -LiteralPath $testFile))

if ($todo.Count -eq 0 -and -not $addTest) { Write-Host 'Nothing to do.'; return }
foreach ($t in $todo) { Write-Host "Will change: $($t.Path)" }
if ($addTest) { Write-Host "Will add:    $testRel" }
if ($DryRun) { Write-Host 'Dry run: nothing written.'; return }

$backup = Join-Path (Join-Path $Project '.patch-backup') ('matching-path-filter-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
foreach ($t in $todo) {
  $dest = Join-Path $backup $t.Path
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
  Copy-Item -LiteralPath $t.File -Destination $dest
}
try {
  foreach ($t in $todo) { [System.IO.File]::WriteAllText($t.File, $t.Text, $enc) }
  if ($addTest) { [System.IO.File]::WriteAllText($testFile, (($t1 -replace "`r`n", "`n") + "`n"), $enc) }
}
catch {
  foreach ($t in $todo) {
    $saved = Join-Path $backup $t.Path
    if (Test-Path -LiteralPath $saved) { Copy-Item -LiteralPath $saved -Destination $t.File -Force }
  }
  throw "Failed, original files put back: $($_.Exception.Message)"
}
Write-Host "Done. Originals are in $backup"
Write-Host 'Restart Forge, then press Ctrl+F5 on the Matching tab so the browser loads the new matching.js.'
