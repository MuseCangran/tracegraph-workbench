"""Ranks, not incompatible raw scores, are combined. Preserve every raw hit."""


def fuse(hits, k=60):
    scores, channels, paths = {}, {}, {}
    seen = set()
    for hit in hits:
        key = (hit.kb_id, hit.chunk_id)
        identity = (key, hit.channel, hit.query_id, hit.round)
        if identity not in seen:
            scores[key] = scores.get(key, 0) + 1 / (k + hit.rank)
            seen.add(identity)
        channels.setdefault(key, set()).add(hit.channel)
        paths.setdefault(key, []).extend(hit.graph_paths)
    return [
        {
            "kb_id": key[0],
            "chunk_id": key[1],
            "rrf_score": score,
            "channels": sorted(channels[key]),
            "graph_paths": paths[key],
        }
        for key, score in sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    ]
