#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The road sets of several countries as one, for the cells they share.

    roads_join.py OUT.json ROADS.json ROADS.json [...]
    roads_join.py --turns OUT.json TURNS.json TURNS.json [...]

Each ROADS.json is osm_roads.py's output for one country, made with --country and
--cut-at-border, so every way names its country and ends at its border. The lists are joined
in the order given. A piece another list already has, same way and same points, is left out.
The report counts the border points: where a way of one country ends on the end of the same
way in another, which is where rd_build.py makes the node the two sides share.
--turns joins osm_turns.py restriction lists the same way.
"""
import collections, json, sys


def join(sets):
    """(ways, report lines) from the road sets, in order."""
    out, seen, dropped = [], set(), 0
    for ways in sets:
        for w in ways:
            if not w.get('country'):
                raise SystemExit('way %s names no country: make each road set with osm_roads.py --country' % w.get('id'))
            key = (w['id'], tuple(map(tuple, w['nodes'])))
            if key in seen: dropped += 1; continue
            seen.add(key); out.append(w)
    per = collections.Counter(w['country'] for w in out)
    ends = collections.defaultdict(set)
    for w in out:
        for p in (w['nodes'][0], w['nodes'][-1]): ends[w['id'], tuple(p)].add(w['country'])
    meet = sum(len(c) > 1 for c in ends.values())
    ids = collections.defaultdict(set)
    for w in out: ids[w['id']].add(w['country'])
    crossing = sum(len(c) > 1 for c in ids.values())
    report = ['country %d: %d pieces' % kv for kv in sorted(per.items())]
    report.append('%d ways lie in more than one country, %d border points where their pieces meet' % (crossing, meet))
    if dropped: report.append('%d pieces left out, already in an earlier set' % dropped)
    return out, report


def main(argv):
    turns = '--turns' in argv
    if turns: argv.remove('--turns')
    if len(argv) < 3: raise SystemExit(__doc__)
    sets = []
    for path in argv[1:]:
        with open(path) as f: sets.append(json.load(f))
    if turns:
        out, report = [r for s in sets for r in s], ['%d turn restrictions' % sum(map(len, sets))]
    else:
        out, report = join(sets)
    with open(argv[0], 'w') as f: json.dump(out, f, ensure_ascii=False)
    for line in report: print(line)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
