"""Example scripts offered in the editor (D60). Each one is a dry run until you press Apply."""
EXAMPLES = [
    {"name": "Orca for files saved by Orca", "description": "Prefer OrcaSlicer for every 3MF that Orca Slicer saved.",
     "code": '''# Every 3MF saved by Orca Slicer gets Orca as its slicer.
orca_files = assets.where(ext="3mf", origin_app="orcaslicer")
log(f"{len(orca_files)} files were saved by Orca")
for a in orca_files:
    if a.preferred_slicer != "orcaslicer":
        a.set_slicer("orcaslicer")
'''},
    {"name": "Bambu Studio for one version", "description": "Prefer Bambu Studio for 3MFs saved by a certain Bambu Studio version.",
     "code": '''# Change the version text to the one you mean (see origin_version on a file).
wanted = "02.0"
old_bambu = assets.where(origin_app="bambu_studio", origin_version__startswith=wanted)
table(old_bambu, "filename", "origin_version", "folder")
old_bambu.set_slicer("bambu_studio")
'''},
    {"name": "3MFs that use 3 or more filaments", "description": "List multi-colour files (colours painted onto the mesh are not counted).",
     "code": '''many = assets.sources().where(ext="3mf").where(lambda a: (a.filaments or 0) >= 3)
table(many.sort("filaments", reverse=True), "filename", "filaments", "origin_app", "folder")
'''},
    {"name": "Never opened files", "description": "Print files you have never opened in Forge, oldest first.",
     "code": '''fresh = assets.sources().where(lambda a: a.never_opened).sort("modified")
table(fresh, "filename", "modified", "folder", limit=100)
log(f"{len(fresh)} print files never opened, {fresh.total_mb} MB")
'''},
    {"name": "Downloaded from a website", "description": "Files downloaded from a site (the address is saved when a file is indexed; run Refresh sources on the Assets page for older files), including files inside a zip that was.",
     "code": '''log(assets.sources().source_hosts())            # every website and how many files came from it
hits = assets.sources().from_site("printables.com")
table(hits, "filename", "source_host", "source_url", "in_zip")
'''},
    {"name": "Slice everything in a folder", "description": "Queue a slice for each product whose model file is under a path.",
     "code": '''# Needs products linked to files (see the Matching page). Slicer is chosen from each file.
folder = "Dragons"
for p in products.all():
    pass   # replace with your own rule, for example: p.queue_slice() for products whose title contains a word
for a in assets.where(path__icontains=folder, ext="3mf"):
    log("file:", a.path)
'''},
    {"name": "Hide older versions and duplicates", "description": "Hide every copy that is not the newest. Nothing on disk changes.",
     "code": '''for a in assets.where(view="other", availability=None):
    if a.group_role in ("older_version", "duplicate") and not a.hidden:
        a.hide()
'''},
    {"name": "Quarantine exact duplicates", "description": "Move identical copies (keeping the newest) into the quarantine folder. Undo with files.undo(batch).",
     "code": '''for sha, copies in files.duplicates(assets.where(in_zip=False)).items():
    keep = copies.sort("modified", reverse=True)[0]
    for a in copies:
        if a.id != keep.id:
            a.quarantine()
'''},
    {"name": "Move a project into one folder", "description": "Move the main copy of each confirmed project into a tidy folder (needs a write location in config).",
     "code": '''target = r"C:\\Organised"        # must be inside filesystem.allowed_write_roots
for p in projects.all(status="confirmed"):
    for a in p.assets().where(group_role="primary", in_zip=False):
        a.move_to(target + "\\\\" + p.name)
'''},
    {"name": "Count by app and version", "description": "A quick report with SQL.",
     "code": '''rows = sql("select origin_app, count(*) as n from assets where origin_app is not null group by origin_app order by n desc")
table(rows, "origin_app", "n")
'''},
]
