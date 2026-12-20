"""Immutable B+ tree nodes, adapted from the Euler-LSM V9.8 directory.

SQLite assigns node IDs. An edge (upper, child_id) has the exact maximum
of that child. One packed node is a logical record, not a physical SQLite page.
"""
from bisect import bisect_left
from struct import Struct

PAIR = Struct(">qq")
LEVEL = Struct(">I")


class Pages:
    def __init__(self, db, order):
        self.db, self.order = db, order
        self.reads = self.writes = 0

    def read(self, ref):
        self.reads += 1
        row = self.db.execute("SELECT body FROM nodes WHERE id=?", (ref,)).fetchone()
        if row is None:
            raise RuntimeError("missing persistent node")
        buf = row[0]
        return LEVEL.unpack_from(buf)[0], list(PAIR.iter_unpack(buf[LEVEL.size:]))

    def emit(self, level, rows):
        if not (0 < len(rows) <= self.order):
            raise RuntimeError("bad node size")
        body = LEVEL.pack(level) + b"".join(PAIR.pack(*r) for r in rows)
        ref = self.db.execute("INSERT INTO nodes(body) VALUES(?)", (body,)).lastrowid
        self.writes += 1
        return rows[-1][0], ref

    def split(self, level, rows):
        if not rows:
            return []
        if len(rows) <= self.order:
            return [self.emit(level, rows)]
        mid = len(rows)//2
        return [self.emit(level, rows[:mid]), self.emit(level, rows[mid:])]

    def change(self, root, key, value):
        path = []
        ref = root
        rows = []
        while ref:
            level, rows = self.read(ref)
            if not level:
                break
            i = min(bisect_left(rows, (key,)), len(rows)-1)
            path.append((level, rows, i))
            ref = rows[i][1]
        pos = bisect_left(rows, (key,))
        if pos < len(rows) and rows[pos][0] == key:
            if rows[pos][1] == value:
                return root
            if value is None:
                rows.pop(pos)
            else:
                rows[pos] = (key, value)
        elif value is None:
            return root
        else:
            rows.insert(pos, (key, value))
        level = 0
        while path:
            height, edges, i = path.pop()
            if height != level + 1 or len(edges) < 2:
                raise RuntimeError("invalid internal node")
            end = i+1
            if len(rows) < self.order//2:
                j = i-1 if i else 1
                sibling_height, other = self.read(edges[j][1])
                if sibling_height != level:
                    raise RuntimeError("height mismatch")
                if j < i:
                    rows, i = other + rows, i-1
                else:
                    rows, end = rows + other, end+1
            edges[i:end] = self.split(level, rows)
            rows, level = edges, height
        if not rows:
            return 0
        if level and len(rows) == 1:
            return rows[0][1]
        parts = self.split(level, rows)
        return parts[0][1] if len(parts) == 1 else self.emit(level+1, parts)[1]

    def scan(self, root, lo, hi):
        if not root or lo > hi:
            return
        stack = [root]
        while stack:
            level, rows = self.read(stack.pop())
            start = bisect_left(rows, (lo,))
            if not level:
                for k, value in rows[start:]:
                    if k > hi:
                        break
                    yield k, value
            else:
                stop = bisect_left(rows, (hi,)) + 1
                stack.extend(q for _, q in reversed(rows[start:stop]))

    def audit(self, root):
        """Verify occupancy, strict ranges, height and edge maxima on one root."""
        def walk(q, top):
            level, rows = self.read(q)
            minimum = (2 if level else 1) if top else self.order//2
            if not minimum <= len(rows) <= self.order:
                raise ValueError("occupancy")
            prev = first = None
            for high, child in rows:
                low = high
                if level:
                    h, low, actual = walk(child, False)
                    if h+1 != level or actual != high:
                        raise ValueError("edge")
                if prev is not None and low <= prev:
                    raise ValueError("order")
                if first is None:
                    first = low
                prev = high
            return level, first, prev
        if root:
            walk(root, True)
