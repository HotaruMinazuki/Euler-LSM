"""Optional benchmark adapter. LMDB transactions + the same persistent Pages tree.

LMDB provides its own cache and page allocator. The explicit version graph
is stored by this adapter. No claim that LMDB has an arbitrary-fork API.
"""
from pathlib import Path
import struct
import lmdb
from euler import LIMIT, OFFSET, encode, number
from pages import LEVEL, PAIR, Pages

ID = struct.Struct(">Q")
META = struct.Struct(">QQQ")
HISTORY = struct.Struct(">QQQ?q")


class LmdbPages(Pages):
    def read(self, ref):
        self.reads += 1
        body = self.db.tx.get(b"p"+ID.pack(ref))
        if body is None:
            raise ValueError("missing node")
        return LEVEL.unpack_from(body)[0], list(PAIR.iter_unpack(body[LEVEL.size:]))

    def emit(self, level, rows):
        if not (0<len(rows)<=self.order):
            raise ValueError("bad page size")
        self.db.last_page += 1
        self.writes += 1
        body = LEVEL.pack(level)+b"".join(PAIR.pack(*r) for r in rows)
        self.db.tx.put(b"p"+ID.pack(self.db.last_page),body)
        return rows[-1][0],self.db.last_page


class LmdbStore:
    def __init__(self,path,*,fanout,map_mib=128,**kwargs):
        self.path = Path(path)
        self.env = lmdb.open(str(path),map_size=map_mib*1024**2,sync=True,
                             metasync=True,writemap=False,readahead=True)
        self.tree = LmdbPages(self,fanout)
        with self.env.begin() as tx:
            _,_,order = self._meta(tx)
        if order != fanout:
            self.env.close()
            raise ValueError("order mismatch")

    def _meta(self,tx):
        raw = tx.get(b"meta")
        return META.unpack(raw) if raw else (0,0,self.tree.order)

    def _root(self,v):
        if v==0:
            return 0
        row = self.tx.get(b"v"+ID.pack(v))
        if not row:
            raise KeyError(v)
        return HISTORY.unpack(row)[0]

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.env.close()

    def write(self,ops):
        ids = []
        with self.env.begin(write=True) as tx:
            self.tx = tx
            v,self.last_page,order = self._meta(tx)
            for p,k,x in ops:
                key = encode(k)
                if p == -1 and ids:
                    p = ids[-1]
                if not 0 <= p <= v:
                    raise KeyError(p)
                if x is not None:
                    number(x,-OFFSET,OFFSET-1)
                root = self.tree.change(self._root(p),key,x)
                v += 1
                tx.put(b"v"+ID.pack(v),HISTORY.pack(root,p,k,x is not None,x or 0))
                ids.append(v)
            tx.put(b"meta",META.pack(v,self.last_page,order))
        return ids

    def get(self,v,key):
        k = encode(key)
        with self.env.begin() as self.tx:
            pair = next(self.tree.scan(self._root(v),k,k),None)
            return None if pair is None else pair[1]

    def range(self,v,lo=0,hi=LIMIT):
        with self.env.begin() as self.tx:
            return [(k+OFFSET,x) for k,x in self.tree.scan(self._root(v),encode(lo),encode(hi))]

    def checkpoint(self):
        self.env.sync(True)
        return (0,)

    def sizes(self):
        return {"main":(self.path/"data.mdb").stat().st_size,
                "lock":(self.path/"lock.mdb").stat().st_size}

    def audit(self):
        with self.env.begin() as self.tx:
            v,n,_ = self._meta(self.tx)
            if self.tx.stat()["entries"]!=v+n+1:
                raise ValueError("metadata")
            self.tree.audit(self._root(v))
            return {"versions":v,"nodes":n,"allocated_bytes":
                    (self.env.info()["last_pgno"]+1)*self.env.stat()["psize"]}
