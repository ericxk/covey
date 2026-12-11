import CoveyFormal

/-!
`lake exe export <dir>` writes what the models decide, case by case, as JSON in `<dir>` (the repository's
`tests/golden/formal/`): the Python tests hold the code to these answers (tests/test_formal_*.py). Run it again
after changing a model: `python3 -B scripts/formal_check.py --write` does, and compresses the dispatch cases.
-/

open CoveyFormal

def jsonBool (b : Bool) : String := if b then "true" else "false"

def jsonList (items : List String) : String := "[" ++ ", ".intercalate items ++ "]"

def quote (s : String) : String := "\"" ++ s ++ "\""

/-! ## The inbound claim's decision table -/

def markerJson : Inbound.Marker → String
  | .absent => quote "absent"
  | .blank => quote "blank"
  | .row c f i => s!"\{\"completed\": {jsonBool c}, \"fate\": {jsonBool f}, \"in_flight\": {jsonBool i}}"

def outcomeName : Inbound.Outcome → String
  | .claim => "claim" | .reclaim => "reclaim" | .inFlight => "in_flight" | .completed => "completed"

def inboundCases : String :=
  jsonList <| Inbound.markers.flatMap fun m => [false, true].flatMap fun recorded => [false, true].map fun alive =>
    s!"\{\"marker\": {markerJson m}, \"recorded\": {jsonBool recorded}, \"alive\": {jsonBool alive}, " ++
    s!"\"outcome\": {quote (outcomeName (Inbound.classify m recorded alive))}}"

/-! ## The job status table -/

def transitions : String :=
  "{" ++ ", ".intercalate (JobStatus.JS.all.map fun s =>
    s!"{quote s.name}: {jsonList ((JobStatus.next s).map (quote ·.name))}") ++ "}"

/-! ## Dispatch passes

Every queue of up to three jobs drawn from five kinds of job, with three sets of running jobs, two slot counts and
three ways the questions were read. A job is written as its topic and a letter: `p` ordinary, `h` ordinary and held,
`a` an answer's continuation, `d` an adopted runner, `k` the butler's or a lead's turn. -/

open Scheduler in
def jobOf (topic : Nat) (letter : Char) (id : Nat) : Job :=
  match letter with
  | 'h' => { id, topic, held := true }
  | 'a' => { id, topic, kind := .answer }
  | 'd' => { id, topic, kind := .adopted }
  | 'k' => { id, topic, keeps := true }
  | _ => { id, topic }

def codes : List String := ["0p", "0h", "0a", "0d", "1p"]

def queues : List (List String) :=
  let rec build : Nat → List (List String)
    | 0 => [[]]
    | n + 1 => [] :: (codes.flatMap fun c => (build n).map (c :: ·))
  (build 3).eraseDups

def jobsOf (cs : List String) (base : Nat) : List Scheduler.Job :=
  cs.zipIdx.map fun (c, i) =>
    match c.toList with
    | [t, l] => jobOf (t.toNat - '0'.toNat) l (base + i)
    | _ => jobOf 0 'p' (base + i)

def dispatchCases : String :=
  let actives : List (List String) := [[], ["0p"], ["2k"]]
  let reads : List (List Nat × List Nat) := [([0, 1], []), ([0, 1], [0]), ([], [])]
  jsonList <| queues.flatMap fun q => actives.flatMap fun a => [1, 3].flatMap fun maxW => reads.map fun (checked, blocked) =>
    let pending := jobsOf q 0
    let active := jobsOf a 100
    let r := Scheduler.dispatch maxW true checked blocked pending active
    let started := (r.active.drop active.length).map (·.id)
    s!"[{jsonList (q.map quote)}, {jsonList (a.map quote)}, {maxW}, {jsonList (checked.map toString)}, " ++
    s!"{jsonList (blocked.map toString)}, {jsonList (started.map toString)}, {jsonBool r.unchecked}]"

def main (args : List String) : IO Unit := do
  let dir := args.headD "."
  IO.FS.writeFile s!"{dir}/inbound_classify.json" (inboundCases ++ "\n")
  IO.FS.writeFile s!"{dir}/job_transitions.json" (transitions ++ "\n")
  IO.FS.writeFile s!"{dir}/scheduler_dispatch.json" (dispatchCases ++ "\n")
  IO.println s!"wrote {dir}/inbound_classify.json, job_transitions.json, scheduler_dispatch.json"
