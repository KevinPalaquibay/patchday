"""Legend metadata used to decorate profiles. Pure data + one lookup function."""

LEGEND_CLASSES = {
    "Bangalore": "Assault", "Fuse": "Assault", "Ash": "Assault", "Mad Maggie": "Assault", "Ballistic": "Assault",
    "Pathfinder": "Skirmisher", "Wraith": "Skirmisher", "Octane": "Skirmisher", "Horizon": "Skirmisher",
    "Revenant": "Skirmisher", "Valkyrie": "Skirmisher", "Alter": "Skirmisher",
    "Bloodhound": "Recon", "Crypto": "Recon", "Seer": "Recon", "Vantage": "Recon", "Sparrow": "Recon",
    "Gibraltar": "Support", "Lifeline": "Support", "Mirage": "Support", "Loba": "Support",
    "Newcastle": "Support", "Conduit": "Support",
    "Caustic": "Controller", "Wattson": "Controller", "Rampart": "Controller", "Catalyst": "Controller",
}

# BAD RELEASE `500-on-profile`: a "cleanup" PR rebuilt the table from a
# spreadsheet that was missing a few of the most-played legends.
_BAD_TABLE = {k: v for k, v in LEGEND_CLASSES.items() if k not in ("Wraith", "Bloodhound", "Pathfinder", "Octane")}


def legend_class(legend: str | None, bad_release: str = "") -> str | None:
    if legend is None:
        return None
    if bad_release == "500-on-profile":
        return _BAD_TABLE[legend]          # KeyError -> HTTP 500 for those players
    return LEGEND_CLASSES.get(legend, "Unknown")
