import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.legends import legend_class  # noqa: E402


def test_known_and_unknown_legends():
    assert legend_class("Wraith") == "Skirmisher"
    assert legend_class("SomeNewLegend") == "Unknown"
    assert legend_class(None) is None


def test_bad_release_raises_for_post_launch_legends():
    for legend in ("Horizon", "Catalyst", "Octane", "Valkyrie"):
        with pytest.raises(KeyError):
            legend_class(legend, bad_release="500-on-profile")
    assert legend_class("Lifeline", bad_release="500-on-profile") == "Support"
