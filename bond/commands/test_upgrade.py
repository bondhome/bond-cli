from bond.commands.upgrade import (
    UpgradeCommand,
    get_branch_string,
    is_release_channel,
    with_presigned_url,
)


def test_release_channels_use_public_feed():
    for branch in ("alpha", "beta", "master", "trunk"):
        assert is_release_channel(get_branch_string(branch, "zermatt"), "zermatt")


def test_dev_branches_are_private():
    for branch in ("feature/foo", "beta/bar", "alpha-zermatt-2"):
        assert not is_release_channel(get_branch_string(branch, "zermatt"), "zermatt")


def test_presigned_url_sets_host_and_path():
    entry = {
        "host": "52.216.251.182",
        "path": "/bond-updates/v2/zermatt/feat-x/zermatt.v1.app.bin",
        "info": "abc:zermatt:v1",
    }
    url = (
        "https://bond-updates.s3.amazonaws.com/v2/zermatt/feat-x/zermatt.v1.app.bin"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef"
    )
    out = with_presigned_url(entry, url)
    assert out["host"] == "bond-updates.s3.amazonaws.com"
    assert out["path"] == (
        "/v2/zermatt/feat-x/zermatt.v1.app.bin"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef"
    )
    assert out["info"] == "abc:zermatt:v1"
    assert entry["host"] == "52.216.251.182"  # caller's entry untouched


def test_age_option_removed():
    assert "--age" not in UpgradeCommand.arguments
