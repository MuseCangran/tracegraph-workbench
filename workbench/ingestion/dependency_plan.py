"""Document dependency diff for an immutable candidate snapshot.

Computation reuse remains content-addressed; this is not an incremental graph
materializer. A changed heading/condition changes the actual downstream input.
"""


def document_diff(previous, current):
    old = {d["document_id"]: d for d in previous}
    new = {d["document_id"]: d for d in current}
    same = sorted(k for k in old.keys() & new.keys()
                  if old[k]["content_hash"] == new[k]["content_hash"])
    return {"version": "document-dependencies-v1", "added": sorted(new.keys()-old.keys()),
            "removed": sorted(old.keys()-new.keys()), "content_unchanged": same,
            "changed": sorted((old.keys() & new.keys())-set(same)),
            "materialization": "full_immutable_revision", "compute_reuse": "exact_semantic_input_cache"}
