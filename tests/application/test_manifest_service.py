import pytest

from ohmymeme.application.sync.transfer import publish_heartbeat
from ohmymeme.domain.manifest import (
    ManifestService,
    ManifestValidationError,
    required_manifest_version,
    strict_json_parse,
)


def test_strict_json_parse_rejects_duplicate_keys_and_nonfinite_values():
    for raw in ('{"a": 1, "a": 2}', '{"a": NaN}'):
        with pytest.raises(ValueError):
            strict_json_parse(raw)


def _manifest() -> bytes:
    return b'''{
      "version": 5,
      "memes": [
        {"filename": "first.png", "name": "first", "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "file_size": 1, "mtime": "1", "sort_order": 0, "dir": ""},
        {"filename": "second.png", "name": "second", "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "file_size": 1, "mtime": "2", "sort_order": 1, "dir": ""}
      ],
      "collections": [
        {"name": "Root", "filenames": ["first.png"], "children": [
          {"name": "Middle", "filenames": [], "children": [
            {"name": "Leaf", "filenames": ["second.png"]}
          ]}
        ]}
      ]
    }'''


def test_parse_preserves_three_level_collection_order():
    service = ManifestService()

    projection = service.parse_json(_manifest())
    legacy = service.parse_json(
        b'{"version":5,"memes":[],"collections":[{"name":"Legacy","filenames":[]}]}'
    )

    assert projection.to_data()["collections"][0]["children"][0]["children"][0][
        "name"
    ] == "Leaf"
    assert [entry["filename"] for entry in projection.to_data()["memes"]] == [
        "first.png",
        "second.png",
    ]
    assert legacy.to_data() == {
        "version": 5,
        "memes": [],
        "collections": [{"name": "Legacy", "filenames": []}],
    }


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b'{"version":5,"version":5,"memes":[],"collections":[]}', "duplicate_key"),
        (b'{"version":5,"memes":[null],"collections":[]}', "entry_not_object"),
        (b'{"version":5,"memes":[{"filename":"../bad.png","sort_order":0,"dir":""}],"collections":[]}', "unsafe_filename"),
        (b'{"version":5,"memes":[{"filename":"a.png","sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","sort_order":0,"dir":""},{"filename":"a.png","sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","sort_order":1,"dir":""}],"collections":[]}', "duplicate_filename"),
        (b'{"version":5,"memes":[],"collections":[{"name":"Foo","filenames":[]},{"name":"foo","filenames":[]}]}', "collection_case_conflict"),
        (b'{"version":7,"memes":[],"collections":[]}', "unsupported_version"),
        (b'{"version":6,"memes":[],"collections":[{"name":"A","filenames":["a.png","A.PNG"]}]}', "duplicate_collection_filename"),
        (b'{"version":5,"memes":[],"collections":[{"name":"bad\\u0000","filenames":[]}]}', "control_character"),
        (b'{"version":5,"memes":[],"collections":[{"name":"\\ud800","filenames":[]}]}', "unpaired_surrogate"),
    ],
)
def test_parse_rejects_unsafe_or_ambiguous_input_without_projection(raw, code):
    service = ManifestService()

    with pytest.raises(ManifestValidationError) as raised:
        service.parse_json(raw)

    assert raised.value.code == code


def test_canonical_bytes_match_jcs_object_sorting_and_number_semantics():
    service = ManifestService()

    canonical = service.canonical_bytes(
        {"\U0001f600": -0.0, "a": [1.0, 1e-6, 1e-7], "\u20ac": "\u000f"}
    )

    assert canonical == b'{"a":[1,0.000001,1e-7],"\xe2\x82\xac":"\\u000f","\xf0\x9f\x98\x80":0}'


def test_parse_ignores_unknown_fields_but_keeps_whitelisted_public_shape():
    service = ManifestService()

    projection = service.parse_json(
        b'{"version":5,"ignored":true,"memes":[{"filename":"a.png","name":"a","sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","file_size":0,"mtime":"","sort_order":0,"dir":"","extra":1}],"collections":[{"name":"A","filenames":["a.png"],"extra":1}]}'
    )

    assert projection.to_data() == {
        "version": 5,
        "memes": [
            {
                "filename": "a.png",
                "name": "a",
                "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "file_size": 0,
                "mtime": "", "sort_order": 0,
                "dir": "",
            }
        ],
        "collections": [{"name": "A", "filenames": ["a.png"]}],
    }


@pytest.mark.parametrize("sha256", ("a" * 63, "A" * 64, "g" * 64))
def test_parse_rejects_noncanonical_remote_sha256(sha256):
    # Given: a remote v3 entry with a non-canonical digest
    manifest = {
        "version": 5,
        "memes": [
            {
                "filename": "asset.png",
                "name": "asset",
                "sha256": sha256,
                "file_size": 1,
                "mtime": "",
                "sort_order": 0,
                "dir": "",
            }
        ],
        "collections": [],
    }

    # When/Then: parsing rejects it before any pull can stage bytes
    with pytest.raises(ManifestValidationError) as raised:
        ManifestService().parse_data(manifest, strict_hash=True)

    assert raised.value.code == "invalid_sha256"


@pytest.mark.parametrize(
    ("entries", "code"),
    [
        ([{"filename": "a.png"}], "missing_sort_order"),
        ([{"filename": "a.png", "sha256": "a" * 64, "sort_order": 0}, {"filename": "b.png", "sha256": "b" * 64, "sort_order": 0}], "duplicate_sort_order"),
        ([{"filename": "A.png", "sha256": "a" * 64, "sort_order": 0}, {"filename": "a.png", "sha256": "b" * 64, "sort_order": 1}], "filename_case_conflict"),
    ],
)
def test_parse_requires_unique_sibling_sort_and_filename_identity(entries, code):
    service = ManifestService()

    with pytest.raises(ManifestValidationError) as raised:
        service.parse_data({"version": 5, "memes": [{"dir": "", **entry} for entry in entries], "collections": []})

    assert raised.value.code == code


def test_failed_heartbeat_contains_only_confirmed_uploaded_entries(tmp_path):
    local = {
        "version": 5,
        "memes": [
                {"filename": "confirmed.png", "name": "confirmed", "sha256": "a" * 64, "file_size": 0, "mtime": "", "sort_order": 0, "dir": ""},
                {"filename": "pending.png", "name": "pending", "sha256": "b" * 64, "file_size": 0, "mtime": "", "sort_order": 1, "dir": ""},
        ],
        "collections": [{"name": "Root", "filenames": ["confirmed.png", "pending.png"]}],
    }

    class Backend:
        def __init__(self):
            self.payload = None

        def upload_file(self, path, _remote_path):
            self.payload = ManifestService().parse_json(path.read_bytes()).to_data()
            return False

    backend = Backend()
    publish_heartbeat(
        backend, "meme-index.json", local, {}, ["confirmed.png"], tmp_path
    )

    assert [entry["filename"] for entry in backend.payload["memes"]] == ["confirmed.png"]
    assert backend.payload["collections"] == [{"name": "Root", "filenames": ["confirmed.png"]}]


def test_parse_preserves_v6_multi_group_members_and_independent_order():
    service = ManifestService()
    data = {
        "version": 6,
        "memes": [
            {
                "filename": f"{i}.webp",
                "name": str(i),
                "sha256": f"{i}" * 64,
                "file_size": i,
                "mtime": str(i),
                "sort_order": i - 1,
                "dir": "TG-1/pack-a" if i <= 3 else "TG-1/pack-b",
            }
            for i in range(1, 6)
        ],
        "collections": [
            {
                "name": "TG-1",
                "filenames": [],
                "children": [
                    {"name": "pack-a", "filenames": ["1.webp", "2.webp", "3.webp"]},
                    {"name": "pack-b", "filenames": ["4.webp", "3.webp", "5.webp"]},
                ],
            }
        ],
    }

    projection = service.parse_data(data, strict_hash=True)

    assert projection.version == 6
    assert projection.to_data() == data


def test_required_manifest_version_uses_v5_for_single_group_and_v6_when_needed():
    single = [{"filename": "a.png", "dir": "TG/pack-a"}]
    assert required_manifest_version(single, []) == 5
    assert (
        required_manifest_version(
            single,
            [
                {
                    "name": "TG",
                    "filenames": [],
                    "children": [{"name": "pack-a", "filenames": ["a.png"]}],
                }
            ],
        )
        == 5
    )
    assert (
        required_manifest_version(
            single,
            [
                {
                    "name": "TG",
                    "filenames": [],
                    "children": [
                        {"name": "pack-a", "filenames": ["a.png"]},
                        {"name": "pack-b", "filenames": ["a.png"]},
                    ],
                }
            ],
        )
        == 6
    )
    assert (
        required_manifest_version(
            [{"filename": "root.png", "dir": ""}],
            [{"name": "pack-a", "filenames": ["root.png"]}],
        )
        == 6
    )
    assert (
        required_manifest_version(
            [{"filename": "moved.png", "dir": "pack-a"}],
            [{"name": "pack-b", "filenames": ["moved.png"]}],
        )
        == 6
    )
