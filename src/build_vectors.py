"""Make the vectors file of the kb-data release. Run by the notes repo's pipeline.

  KB_DATA=<dir with notes/ and release/> python src/build_vectors.py
Embeds the passages of the notes and of every source in release/ that the vectors file there lacks, drops those no
longer used, and writes the file back.
"""

import time

import embed
import lookup
import passages
import release

start = time.time()
model = embed.load()
if model is None:
    raise SystemExit("no embedding model: set EMBED_DIR")
kept = len(model.keys)
ps = passages.Passages(lookup.Index().docs)
ps.add_vectors()
name = model.export(ps.texts(), release.DIR)
print(f"{name}: {len(set(ps.texts()))} passages, {kept} known before, {time.time() - start:.0f} s")
