import Euler

namespace Euler

/- A second executable index with arbitrary epoch boundaries and optional
   materialization. A patch has three outcomes (no record, delete, replace).
   Its fallback is the value at the external anchor, inherited on local forks.
   Functions represent immutable roots, never the oracle. -/
def overlay (t k : Nat) (fallback : Val) : List Row → Val
  | [] => fallback
  | r :: tail =>
    if r.key = k ∧ r.enter ≤ t ∧ t < r.leave then r.val else overlay t k fallback tail

theorem overlay_old (p t k : Nat) (f : Val) (rows : List Row) :
    overlay (bump p t) k f (rows.map (shift p)) = overlay t k f rows := by
  induction rows with
  | nil => rfl
  | cons r rows ih =>
    simp only [List.map_cons, overlay, shift, bump_order, bump_strict, ih]

theorem overlay_inherit (p k : Nat) (f : Val) (rows : List Row) :
    overlay (p+1) k f (rows.map (shift p)) = overlay p k f rows := by
  induction rows with
  | nil => rfl
  | cons r rows ih =>
    simp only [List.map_cons, overlay, shift, enters, leaves, ih]

structure Epoch where
  index : Index
  support : List Nat
  base : Nat → Nat → Val

def Epoch.empty : Epoch := ⟨Index.empty, [], fun _ _ => none⟩

def Epoch.get (e : Epoch) (v k : Nat) : Val :=
  overlay (position v e.index.rows) k (e.base v k) e.index.rows

def Epoch.range (e : Epoch) (v lo hi : Nat) : List Pair :=
  (e.support.filter fun k => decide (lo ≤ k ∧ k ≤ hi)).filterMap (pick (e.get v))

def Epoch.add (e : Epoch) (p k : Nat) (x : Val) : Epoch :=
  ⟨e.index.add p k x, insertKey k e.support,
   fun v => if v = e.index.next then e.base p else e.base v⟩

/- A concrete sparse snapshot, also used to specify a promoted root. -/
def assoc (k : Nat) : List Pair → Val
  | [] => none
  | (a,x)::xs => if a = k then some x else assoc k xs

def Epoch.snapshot (e : Epoch) (v : Nat) : List Pair :=
  e.support.filterMap (pick (e.get v))

def Epoch.seal (e : Epoch) (materialize : Bool) : Epoch :=
  ⟨⟨e.index.next, []⟩, e.support, fun v =>
    if materialize then
      let rows := e.snapshot v
      fun k => assoc k rows
    else e.get v⟩

theorem assoc_pick (f : Nat → Val) (xs : List Nat) (k : Nat) :
    assoc k (xs.filterMap (pick f)) = if k ∈ xs then f k else none := by
  induction xs with
  | nil => simp [assoc]
  | cons a xs ih =>
    cases ha : f a with
    | none =>
      by_cases h : a = k
      · subst a
        simp [List.filterMap_cons, pick, ha, ih]
      · simp [List.filterMap_cons, pick, ha, ih, Ne.symm h]
    | some x =>
      by_cases h : a = k
      · subst a
        simp [List.filterMap_cons, pick, ha, assoc]
      · simp [List.filterMap_cons, pick, ha, assoc, ih, h, Ne.symm h]

theorem epoch_old (e : Epoch) (v p x k : Nat) (y : Val) (h : v ≠ e.index.next) :
    (e.add p x y).get v k = e.get v k := by
  simp only [Epoch.get, Epoch.add, Index.add, position, if_neg h, position_shift, overlay]
  rw [if_neg (fun h' => gap _ _ h'.2), overlay_old]

theorem epoch_child (e : Epoch) (p x k : Nat) (y : Val) :
    (e.add p x y).get e.index.next k = if x = k then y else e.get p k := by
  simp [Epoch.get, Epoch.add, Index.add, position, overlay, overlay_inherit]

structure EInv (e : Epoch) (o : Oracle) : Prop where
  ids : e.index.next = o.next
  point : ∀ v k, e.get v k = o.get v k
  ordered : e.support.Pairwise (· < ·)
  covers : ∀ v k, k ∉ e.support → e.get v k = none

theorem epoch_initial : EInv Epoch.empty Oracle.empty := by
  constructor
  · rfl
  · intro v k; rfl
  · exact List.Pairwise.nil
  · intro v k _; rfl

theorem epoch_add {e : Epoch} {o : Oracle} (h : EInv e o) (p x : Nat) (y : Val) :
    EInv (e.add p x y) (o.add p x y) := by
  constructor
  · simp [Epoch.add, Index.add, Oracle.add, h.ids]
  · intro v k
    by_cases eq : v = e.index.next
    · subst v
      rw [epoch_child]
      simp [Oracle.add, h.ids, h.point]
    · rw [epoch_old _ _ _ _ _ _ eq]
      simp [Oracle.add, ← h.ids, eq, h.point]
  · exact ordered_insertKey _ _ h.ordered
  · intro v k hk
    simp only [Epoch.add, mem_insertKey, not_or] at hk
    by_cases eq : v = e.index.next
    · subst v
      rw [epoch_child, if_neg (Ne.symm hk.1)]
      exact h.covers p k hk.2
    · rw [epoch_old _ _ _ _ _ _ eq]
      exact h.covers v k hk.2

theorem snapshot_correct {e : Epoch} {o : Oracle} (h : EInv e o) (v k : Nat) :
    assoc k (e.snapshot v) = e.get v k := by
  rw [Epoch.snapshot, assoc_pick]
  split
  · rfl
  · rename_i hn
    exact (h.covers v k hn).symm

theorem seal_preserves {e : Epoch} {o : Oracle} (h : EInv e o) (m : Bool) (v k : Nat) :
    (e.seal m).get v k = e.get v k := by
  cases m with
  | false => rfl
  | true => exact snapshot_correct h v k

theorem seal_inv {e : Epoch} {o : Oracle} (h : EInv e o) (m : Bool) :
    EInv (e.seal m) o := by
  constructor
  · exact h.ids
  · intro v k
    rw [seal_preserves h, h.point]
  · exact h.ordered
  · intro v k hk
    rw [seal_preserves h]
    exact h.covers _ _ hk

theorem epoch_range {e : Epoch} {o : Oracle} (h : EInv e o) (v lo hi : Nat) :
    e.range v lo hi = o.range v lo hi := by
  apply ordered_unique
  · exact ordered_pick _ _ (List.Pairwise.filter _ h.ordered)
  · exact ordered_pick _ _ (List.pairwise_lt_range' 1)
  · rintro ⟨k,x⟩
    simp only [Epoch.range, Oracle.range, mem_pick, List.mem_filter, decide_eq_true_eq, mem_interval]
    rw [← h.point v k]
    constructor
    · rintro ⟨⟨_, bounds⟩, hit⟩
      exact ⟨bounds, hit⟩
    · rintro ⟨bounds, hit⟩
      have hk : k ∈ e.support := by
        apply Classical.byContradiction
        intro hn
        rw [h.covers v k hn] at hit
        contradiction
      exact ⟨⟨hk, bounds⟩, hit⟩


/- A policy can seal after any operation. Nothing requires the caller
   to choose in advance. Both direct references and snapshots are allowed. -/
abbrev Policy := Epoch → Cmd → Option Bool

def boundary (e : Epoch) : Option Bool → Epoch
  | none => e
  | some m => e.seal m

def localStep (e : Epoch) : Cmd → Epoch × Reply
  | .put p x y => (e.add p x (some y), .handle e.index.next)
  | .del p x => (e.add p x none, .handle e.index.next)
  | .get v x => (e, .point (e.get v x))
  | .scan v l h => (e, .pairs (e.range v l h))
  | .clone v => (e, .handle v)

def epochStep (policy : Policy) (e : Epoch) (c : Cmd) : Epoch × Reply :=
  let r := localStep e c
  (boundary r.1 (policy r.1 c), r.2)

theorem local_correct {e : Epoch} {o : Oracle} (h : EInv e o) (c : Cmd) :
    EInv (localStep e c).1 (oracleStep o c).1 ∧
    (localStep e c).2 = (oracleStep o c).2 := by
  cases c with
  | put p k y => exact ⟨epoch_add h p k (some y), congrArg Reply.handle h.ids⟩
  | del p k => exact ⟨epoch_add h p k none, congrArg Reply.handle h.ids⟩
  | get v k => exact ⟨h, congrArg Reply.point (h.point v k)⟩
  | scan v l u => exact ⟨h, congrArg Reply.pairs (epoch_range h v l u)⟩
  | clone _ => exact ⟨h, rfl⟩

theorem boundary_inv {e : Epoch} {o : Oracle} (h : EInv e o) (m : Option Bool) :
    EInv (boundary e m) o := by
  cases m with
  | none => exact h
  | some b => exact seal_inv h b

theorem epoch_simulation (policy : Policy) (cs : List Cmd) {e : Epoch} {o : Oracle}
    (h : EInv e o) :
    EInv (run (epochStep policy) e cs).1 (run oracleStep o cs).1 ∧
    (run (epochStep policy) e cs).2 = (run oracleStep o cs).2 := by
  induction cs generalizing e o with
  | nil => exact ⟨h,rfl⟩
  | cons c cs ih =>
    obtain ⟨h1,h2⟩ := local_correct h c
    have step : EInv (epochStep policy e c).1 (oracleStep o c).1 :=
      boundary_inv h1 _
    have same : (epochStep policy e c).2 = (oracleStep o c).2 := h2
    obtain ⟨last,tail⟩ := ih step
    refine ⟨last, ?_⟩
    simp only [run,same,tail]

theorem epoch_end_to_end (policy : Policy) (cs : List Cmd) :
    (run (epochStep policy) Epoch.empty cs).2 = (run oracleStep Oracle.empty cs).2 :=
  (epoch_simulation policy cs epoch_initial).2

theorem epoch_reachable (policy : Policy) (cs : List Cmd) :
    EInv (run (epochStep policy) Epoch.empty cs).1 (run oracleStep Oracle.empty cs).1 :=
  (epoch_simulation policy cs epoch_initial).1

def periodic (width : Nat) (snapshotAt : Nat) : Policy := fun e c =>
  let n := e.index.next - 1
  match c with
  | .put .. | .del .. =>
    if width > 0 ∧ n % width = 0 then some (n == snapshotAt) else none
  | _ => none

end Euler
#print axioms Euler.snapshot_correct
#print axioms Euler.seal_preserves
#print axioms Euler.epoch_range
#print axioms Euler.epoch_reachable
#print axioms Euler.epoch_end_to_end
