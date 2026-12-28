"""Adapted from DuckPad src/duckpad/graph.py @11971cc62
MIT License

Copyright (c) 2026 Hugues

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
from collections.abc import Iterable


def reachable(seeds: Iterable[str], edges: list[dict], upstream: bool) -> set[str]:
    """Return the seeds and every node reachable against (upstream) or along the edges."""
    origin, destination = ("target", "source") if upstream else ("source", "target")
    result = set(seeds)
    while True:
        extended = result | {edge[destination] for edge in edges if edge[origin] in result}
        if extended == result:
            return result
        result = extended


def topological(nodes, edges, tolerant=False):
    """Order nodes in waves, each in node order, in time linear in the nodes and edges.

    An edge from a missing source never resolves, like a cycle.
    """
    position = {key: index for index, key in enumerate(nodes)}
    waiting: dict[str, set[str]] = {key: set() for key in position}
    dependents: dict[str, set[str]] = {}
    for edge in edges:
        if edge["target"] in waiting:
            waiting[edge["target"]].add(edge["source"])
            dependents.setdefault(edge["source"], set()).add(edge["target"])
    ordered: list[str] = []
    ready = [key for key, sources in waiting.items() if not sources]
    while ready:
        ordered.extend(ready)
        released = set()
        for key in ready:
            for target in dependents.get(key, ()):
                waiting[target].discard(key)
                if not waiting[target]:
                    released.add(target)
        ready = sorted(released, key=position.__getitem__)
    if len(ordered) < len(position):
        if not tolerant:
            raise ValueError("The graph contains a cycle")
        done = set(ordered)
        remaining = [key for key in position if key not in done]
        for key in remaining:
            nodes[key]["error"] = "This node is part of, or depends on, a graph cycle"
        ordered.extend(remaining)
    return ordered
