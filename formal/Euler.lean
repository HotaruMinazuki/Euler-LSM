import Std

/- Executable first-child Euler index. No bound on versions or tree depth.
   Rows are newest first. Slots [enter, leave) encode ancestry.
   Parent 0 is the empty version, with virtual entry 0. -/
namespace Euler

abbrev Key := Nat
abbrev Val := Option Int
abbrev Version := Nat
abbrev Pair := Nat × Int

structure Row where
  id : Version
  enter : Nat
  leave : Nat
  key : Key
  val : Val
  deriving Repr

def bump (p x : Nat) : Nat := if p < x then x + 2 else x

def shift (p : Nat) (r : Row) : Row :=
  {r with enter := bump p r.enter, leave := bump p r.leave}

def position (v : Version) : List Row → Nat
  | [] => 0
  | r :: tail => if v = r.id then r.enter else position v tail

def atTime (t k : Nat) : List Row → Val
  | [] => none
  | r :: tail =>
    if r.key = k ∧ r.enter ≤ t ∧ t < r.leave then r.val else atTime t k tail

structure Index where
  next : Nat
  rows : List Row
  deriving Repr

def Index.empty : Index := ⟨1, []⟩

def Index.get (i : Index) (v k : Nat) : Val :=
  atTime (position v i.rows) k i.rows

def Index.add (i : Index) (parent key : Nat) (val : Val) : Index :=
  let p := position parent i.rows
  ⟨i.next + 1, ⟨i.next, p + 1, p + 2, key, val⟩ :: i.rows.map (shift p)⟩

theorem bump_order (p a b : Nat) : bump p a ≤ bump p b ↔ a ≤ b := by
  unfold bump
  split <;> split <;> omega

theorem bump_strict (p a b : Nat) : bump p a < bump p b ↔ a < b := by
  unfold bump
  split <;> split <;> omega

theorem gap (p t : Nat) : ¬(p+1 ≤ bump p t ∧ bump p t < p+2) := by
  unfold bump
  split <;> omega

theorem enters (p a : Nat) : bump p a ≤ p+1 ↔ a ≤ p := by
  unfold bump
  split <;> omega

theorem leaves (p a : Nat) : p+1 < bump p a ↔ p < a := by
  unfold bump
  split <;> omega

theorem position_shift (p v : Nat) (rs : List Row) :
    position v (rs.map (shift p)) = bump p (position v rs) := by
  induction rs with
  | nil => simp [position, bump]
  | cons r rs ih =>
    by_cases h : v = r.id <;> simp [position, shift, h, ih]

theorem time_shift (p t k : Nat) (rs : List Row) :
    atTime (bump p t) k (rs.map (shift p)) = atTime t k rs := by
  induction rs with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.map_cons, atTime, shift, bump_order, bump_strict, ih]

theorem inherit_time (p k : Nat) (rs : List Row) :
    atTime (p+1) k (rs.map (shift p)) = atTime p k rs := by
  induction rs with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.map_cons, atTime, shift, enters, leaves, ih]

theorem historical (i : Index) (v parent key k : Nat) (val : Val) (h : v ≠ i.next) :
    (i.add parent key val).get v k = i.get v k := by
  simp only [Index.get, Index.add, position, if_neg h, position_shift, atTime]
  rw [if_neg (fun h' => gap _ _ h'.2), time_shift]

theorem child (i : Index) (parent key k : Nat) (val : Val) :
    (i.add parent key val).get i.next k =
      if key = k then val else i.get parent k := by
  simp [Index.get, Index.add, position, atTime, inherit_time]

/- An independent, immutable map oracle. The engine uses interval stabbing
   and has no access to these maps. -/
structure Oracle where
  next : Nat
  get : Version → Key → Val

def Oracle.empty : Oracle := ⟨1, fun _ _ => none⟩

def Oracle.add (o : Oracle) (p x : Nat) (y : Val) : Oracle :=
  ⟨o.next+1, fun v k =>
    if v = o.next then (if x = k then y else o.get p k) else o.get v k⟩

structure Refines (i : Index) (o : Oracle) : Prop where
  ids : i.next = o.next
  point : ∀ v k, i.get v k = o.get v k

theorem initial : Refines Index.empty Oracle.empty := by
  constructor
  · rfl
  · intro v k
    rfl

theorem update {i : Index} {o : Oracle} (inv : Refines i o)
    (p x : Nat) (y : Val) : Refines (i.add p x y) (o.add p x y) := by
  constructor
  · simp [Index.add, Oracle.add, inv.ids]
  · intro v k
    by_cases h : v = i.next
    · subst v
      rw [child]
      simp [Oracle.add, inv.ids, inv.point]
    · rw [historical _ _ _ _ _ _ h]
      simp [Oracle.add, ← inv.ids, h, inv.point]

/- Collect just the keys present in the row log. The oracle enumerates the
   mathematical interval instead. No scan over the uint64 universe in the index. -/
def insertKey (x : Nat) : List Nat → List Nat
  | [] => [x]
  | y :: ys => if x < y then x :: y :: ys
    else if x = y then y :: ys else y :: insertKey x ys

def keys : List Row → List Nat
  | [] => []
  | r :: rs => insertKey r.key (keys rs)

theorem mem_insertKey (k x : Nat) (xs : List Nat) :
    k ∈ insertKey x xs ↔ k = x ∨ k ∈ xs := by
  induction xs with
  | nil => simp [insertKey]
  | cons y ys ih =>
    simp only [insertKey]
    split
    · simp
    · split
      · subst y
        simp
      · simp [ih, or_left_comm]

theorem ordered_insertKey (x : Nat) (xs : List Nat) (h : xs.Pairwise (· < ·)) :
    (insertKey x xs).Pairwise (· < ·) := by
  induction xs with
  | nil => simp [insertKey]
  | cons y ys ih =>
    have hy := List.pairwise_cons.mp h
    simp only [insertKey]
    split
    · rename_i hxy
      refine List.pairwise_cons.mpr ⟨?_, h⟩
      intro z hz
      rcases List.mem_cons.mp hz with rfl | hz
      · exact hxy
      · exact Nat.lt_trans hxy (hy.1 z hz)
    · split
      · exact h
      · refine List.pairwise_cons.mpr ⟨?_, ih hy.2⟩
        intro z hz
        rcases (mem_insertKey z x ys).mp hz with rfl | hz
        · omega
        · exact hy.1 z hz

theorem ordered_keys (rs : List Row) : (keys rs).Pairwise (· < ·) := by
  induction rs with
  | nil => simp [keys]
  | cons r rs ih => exact ordered_insertKey _ _ ih

theorem time_key (rs : List Row) (t k : Nat) (x : Int)
    (h : atTime t k rs = some x) : k ∈ keys rs := by
  induction rs with
  | nil => simp [atTime] at h
  | cons r rs ih =>
    rw [keys, mem_insertKey]
    simp only [atTime] at h
    split at h
    · rename_i hc
      exact Or.inl hc.1.symm
    · exact Or.inr (ih h)

def pick (get : Nat → Val) (k : Nat) : Option Pair :=
  (get k).map (fun x => (k, x))

def Index.range (i : Index) (v lo hi : Nat) : List Pair :=
  ((keys i.rows).filter fun k => decide (lo ≤ k ∧ k ≤ hi)).filterMap (pick (i.get v))

def Oracle.range (o : Oracle) (v lo hi : Nat) : List Pair :=
  (List.range' lo (hi+1-lo)).filterMap (pick (o.get v))

theorem mem_pick (f : Nat → Val) (ks : List Nat) (k : Nat) (x : Int) :
    (k,x) ∈ ks.filterMap (pick f) ↔ k ∈ ks ∧ f k = some x := by
  simp [List.mem_filterMap, pick]

def Before (a b : Pair) : Prop := a.1 < b.1

theorem ordered_pick (f : Nat → Val) (ks : List Nat) (h : ks.Pairwise (· < ·)) :
    (ks.filterMap (pick f)).Pairwise Before := by
  induction ks with
  | nil => simp
  | cons a ks ih =>
    have ha := List.pairwise_cons.mp h
    cases hx : f a with
    | none =>
      simp only [List.filterMap_cons, pick, hx, Option.map_none]
      exact ih ha.2
    | some x =>
      simp only [List.filterMap_cons, pick, hx, Option.map_some]
      refine List.pairwise_cons.mpr ⟨?_, ih ha.2⟩
      rintro ⟨b,y⟩ hb
      exact ha.1 b ((mem_pick f ks b y).mp hb).1

theorem ordered_unique {xs ys : List Pair} (hx : xs.Pairwise Before)
    (hy : ys.Pairwise Before) (he : ∀ z, z ∈ xs ↔ z ∈ ys) : xs = ys := by
  induction xs generalizing ys with
  | nil =>
    cases ys with
    | nil => rfl
    | cons b bs => have := he b; simp at this
  | cons a xs ih =>
    cases ys with
    | nil => have := he a; simp at this
    | cons b ys =>
      have ax := List.pairwise_cons.mp hx
      have bys := List.pairwise_cons.mp hy
      have ab : a = b := by
        by_cases eq : a = b
        · exact eq
        · have h1 := (he a).mp (by simp)
          have h2 := (he b).mpr (by simp)
          have h3 := bys.1 a ((List.mem_cons.mp h1).resolve_left eq)
          have h4 := ax.1 b ((List.mem_cons.mp h2).resolve_left (Ne.symm eq))
          exact False.elim (Nat.lt_asymm h3 h4)
      subst b
      refine congrArg (List.cons a) (ih ax.2 bys.2 ?_)
      intro z
      by_cases eq : z = a
      · subst z
        constructor
        · intro h
          exact False.elim ((Nat.lt_irrefl a.1) (ax.1 a h))
        · intro h
          exact False.elim ((Nat.lt_irrefl a.1) (bys.1 a h))
      · simpa [eq] using he z

theorem mem_interval (k lo hi : Nat) :
    k ∈ List.range' lo (hi+1-lo) ↔ lo ≤ k ∧ k ≤ hi := by
  rw [List.mem_range']
  simp only [Nat.one_mul]
  constructor
  · rintro ⟨j, hj, he⟩
    omega
  · intro h
    exact ⟨k-lo, by omega, by omega⟩

theorem range_correct {i : Index} {o : Oracle} (inv : Refines i o) (v lo hi : Nat) :
    i.range v lo hi = o.range v lo hi := by
  unfold Index.range Oracle.range
  apply ordered_unique
  · exact ordered_pick _ _ (List.Pairwise.filter _ (ordered_keys i.rows))
  · exact ordered_pick _ _ (List.pairwise_lt_range' 1)
  · rintro ⟨k,x⟩
    simp only [mem_pick, List.mem_filter, decide_eq_true_eq, mem_interval]
    rw [← inv.point v k]
    constructor
    · rintro ⟨⟨_, bounds⟩, hit⟩
      exact ⟨bounds, hit⟩
    · rintro ⟨bounds, hit⟩
      exact ⟨⟨time_key i.rows (position v i.rows) k x hit, bounds⟩, hit⟩

theorem range_membership (i : Index) (v lo hi k : Nat) (x : Int) :
    (k,x) ∈ i.range v lo hi ↔ (lo ≤ k ∧ k ≤ hi) ∧ i.get v k = some x := by
  simp only [Index.range, mem_pick, List.mem_filter, decide_eq_true_eq]
  constructor
  · rintro ⟨⟨_, bounds⟩, hit⟩
    exact ⟨bounds, hit⟩
  · rintro ⟨bounds, hit⟩
    exact ⟨⟨time_key i.rows (position v i.rows) k x hit, bounds⟩, hit⟩

theorem range_ordered (i : Index) (v lo hi : Nat) :
    (i.range v lo hi).Pairwise Before :=
  ordered_pick _ _ (List.Pairwise.filter _ (ordered_keys i.rows))

/- Commands and returned values are observable, not just the final state. -/
inductive Cmd where
  | put (p k : Nat) (y : Int)
  | del (p k : Nat)
  | get (v k : Nat)
  | scan (v lo hi : Nat)
  | clone (v : Nat)
  deriving Repr

inductive Reply where
  | handle (v : Nat)
  | point (x : Val)
  | pairs (xs : List Pair)
  deriving Repr, DecidableEq

def candidateStep (i : Index) : Cmd → Index × Reply
  | .put p x y => (i.add p x (some y), .handle i.next)
  | .del p x => (i.add p x none, .handle i.next)
  | .get v x => (i, .point (i.get v x))
  | .scan v l h => (i, .pairs (i.range v l h))
  | .clone v => (i, .handle v)

def oracleStep (o : Oracle) : Cmd → Oracle × Reply
  | .put p x y => (o.add p x (some y), .handle o.next)
  | .del p x => (o.add p x none, .handle o.next)
  | .get v x => (o, .point (o.get v x))
  | .scan v l h => (o, .pairs (o.range v l h))
  | .clone v => (o, .handle v)

theorem step_correct {i : Index} {o : Oracle} (inv : Refines i o) (c : Cmd) :
    Refines (candidateStep i c).1 (oracleStep o c).1 ∧
    (candidateStep i c).2 = (oracleStep o c).2 := by
  cases c with
  | put p k y => exact ⟨update inv p k (some y), congrArg Reply.handle inv.ids⟩
  | del p k => exact ⟨update inv p k none, congrArg Reply.handle inv.ids⟩
  | get v k => exact ⟨inv, congrArg Reply.point (inv.point v k)⟩
  | scan v l h => exact ⟨inv, congrArg Reply.pairs (range_correct inv v l h)⟩
  | clone _ => exact ⟨inv, rfl⟩

def run {σ : Type} (step : σ → Cmd → σ × Reply) (s : σ) : List Cmd → σ × List Reply
  | [] => (s, [])
  | c :: cs =>
    let now := step s c
    let later := run step now.1 cs
    (later.1, now.2 :: later.2)

theorem simulation (cs : List Cmd) {i : Index} {o : Oracle} (inv : Refines i o) :
    Refines (run candidateStep i cs).1 (run oracleStep o cs).1 ∧
    (run candidateStep i cs).2 = (run oracleStep o cs).2 := by
  induction cs generalizing i o with
  | nil => exact ⟨inv, rfl⟩
  | cons c cs ih =>
    obtain ⟨stepInv, same⟩ := step_correct inv c
    obtain ⟨endInv, sameTail⟩ := ih stepInv
    refine ⟨endInv, ?_⟩
    simp only [run, same, sameTail]

theorem reachable (cs : List Cmd) :
    Refines (run candidateStep Index.empty cs).1 (run oracleStep Oracle.empty cs).1 :=
  (simulation cs initial).1

theorem end_to_end (cs : List Cmd) :
    (run candidateStep Index.empty cs).2 = (run oracleStep Oracle.empty cs).2 :=
  (simulation cs initial).2

end Euler

#print axioms Euler.historical
#print axioms Euler.child
#print axioms Euler.range_correct
#print axioms Euler.reachable
#print axioms Euler.end_to_end
