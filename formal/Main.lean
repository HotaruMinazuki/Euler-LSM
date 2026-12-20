import Epoch
open Euler

def parse (s : String) : Option Cmd :=
  match s.trim.splitOn " " with
  | ["p",v,k,x] => some (.put v.toNat! k.toNat! x.toInt!)
  | ["d",v,k] => some (.del v.toNat! k.toNat!)
  | ["g",v,k] => some (.get v.toNat! k.toNat!)
  | ["r",v,l,h] => some (.scan v.toNat! l.toNat! h.toNat!)
  | ["c",v] => some (.clone v.toNat!)
  | _ => none

def render : Reply → String
  | .handle v => "v " ++ toString v
  | .point none => "n"
  | .point (some x) => "x " ++ toString x
  | .pairs xs => "r" ++ String.join (xs.map fun p => " " ++ toString p.1 ++ "=" ++ toString p.2)

def drive {S : Type} (initialState : S) (step : S → Cmd → S × Reply) : IO Unit := do
  let stdin ← IO.getStdin
  let mut i := initialState
  repeat
    let line ← stdin.getLine
    if line.isEmpty then break
    match parse line with
    | none => throw (IO.userError "invalid command")
    | some cmd =>
      let (j, reply) := step i cmd
      IO.println (render reply)
      i := j


def main (args : List String) : IO Unit :=
  match args with
  | [] => drive Index.empty candidateStep
  | [w,m] => drive Epoch.empty (epochStep (periodic w.toNat! m.toNat!))
  | _ => throw (IO.userError "usage: trace [epochWidth snapshotAt]")
