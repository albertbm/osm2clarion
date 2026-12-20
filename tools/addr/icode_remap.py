#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the icode step left for the steps after it: the area tree written anew and the way
from the card's ladders to its rows (moves.json of icode_rebuild.py).

A ladder is a row's place in the area tree: the country's ordinal, then the row's index
among its siblings at each level. The card's own files (ADDRE, INTER, POINT, ...) carry
the ladders of the factory tree; once the tree is written anew those no longer name the
same rows, so every step that reads a factory ladder sends it through Remap.
"""
import json
import os

LOCAL = 20          # the local-language frame


class Remap:
    """Old ladders to new ones, and the rows of the new tree."""

    def __init__(self, pairs=(), tree=None):
        self.map = {tuple(a): tuple(b) for a, b in pairs}
        # every row of the new tree: (ladder, name, (lat, lon) or None)
        self.tree = [(tuple(r[0]), r[1], tuple(r[2:4]) or None) for r in tree] if tree is not None else None
        self.unmatched: set[tuple[int, ...]] = set()       # old rows the new tree has no row of that name for
        # ladder: {frame language: name}, None where the spec gave none
        self.own_names: dict[tuple[int, ...], dict[int, str]] | None = None

    @property
    def rebuilt(self):
        return self.tree is not None

    def __call__(self, ladder):
        lad = tuple(ladder)
        for k in range(len(lad), 0, -1):     # the longest prefix with a new place
            new = self.map.get(lad[:k])
            if new is not None:
                return new + lad[k:]
        return lad

    def __bool__(self):
        return self.rebuilt

    @classmethod
    def load(cls, icode_dir):
        """The remap an icode step left in icode_dir (an empty one where there is none)."""
        p = os.path.join(icode_dir or '', 'moves.json')
        if not icode_dir or not os.path.exists(p):
            return cls()
        with open(p) as f:
            m = json.load(f)
        r = cls(m.get('remap', ()), m.get('tree'))
        r.unmatched = {tuple(a) for a in m.get('unmatched', ())}
        if 'own_names' in m:
            r.own_names = {tuple(a): {int(k): v for k, v in t.items()} for a, t in m['own_names']}
        return r


def area_icode(icode_dir, card_ic):
    """(ICODE bytes, Remap): the icode step's ICODE001.DAT where it wrote one, else the card's."""
    p = os.path.join(icode_dir or '', 'ICODE001.DAT')
    if icode_dir and os.path.exists(p):
        with open(p, 'rb') as f:
            return f.read(), Remap.load(icode_dir)
    return card_ic, Remap()
