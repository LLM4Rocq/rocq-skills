(* Modified from the Apache-2.0 SRES Rocq probe for the manifest-driven assumption audit. *)
open Names
open Declarations

let count = ref 0

let row fields =
  incr count;
  let hex s =
    String.concat "" (List.init (String.length s)
      (fun i -> Printf.sprintf "%02x" (Char.code s.[i]))) in
  Printf.printf "ROCQ-AUDIT-1 %s\n%!" (String.concat ":" (List.map hex fields))

let dir = Libnames.dirpath_of_string
let env () = Global.env ()
let constant = Constant.canonical
let mind = MutInd.canonical

(* A context-independent representation of a bounded monomorphic type grammar.
   Return an unknown fingerprint for other types. It is an equality of
   representations and deliberately ignores binder spelling. *)
let rec type_term t =
  let name kn = KerName.to_string kn in
  let empty u = UVars.Instance.is_empty u in
  let pair tag x y = "(" ^ tag ^ " " ^ type_term x ^ " " ^ type_term y ^ ")" in
  match Constr.kind t with
  | Rel i -> "(rel " ^ string_of_int i ^ ")"
  | Sort s when Sorts.is_prop s -> "Prop"
  | Sort s when Sorts.is_set s -> "Set"
  | Sort s when Sorts.is_sprop s -> "SProp"
  | Const (c, u) when empty u -> "(const " ^ name (Constant.user c) ^ " " ^ name (constant c) ^ ")"
  | Ind ((m, i), u) when empty u ->
      Printf.sprintf "(ind %s %s %d)" (name (MutInd.user m)) (name (mind m)) i
  | Prod (b, x, y) when Context.binder_relevance b = Sorts.Relevant -> pair "prod-relevant" x y
  | Prod (b, x, y) when Context.binder_relevance b = Sorts.Irrelevant -> pair "prod-irrelevant" x y
  | App (f, xs) ->
      "(app " ^ String.concat " " (List.map type_term (f :: Array.to_list xs)) ^ ")"
  | _ -> raise Not_found

let pp_type cb =
  match cb.const_universes with
  | Monomorphic -> (try type_term cb.const_type with Not_found -> "")
  | Polymorphic _ -> ""

let rec library = function
  | ModPath.MPfile dp -> DirPath.to_string dp
  | ModPath.MPdot (mp, _) -> library mp
  | ModPath.MPbound _ -> failwith "unresolved functor parameter"

let emit tag kind kn ty =
  row [tag; kind; KerName.to_string kn; library (KerName.modpath kn); ty]

let subject = function
  | GlobRef.ConstRef c -> constant c
  | GlobRef.IndRef (m, _) | GlobRef.ConstructRef ((m, _), _) -> mind m
  | GlobRef.VarRef _ -> failwith "unexpected section variable"

let flag n b = row ["flag"; n; string_of_bool b]
let environment () =
  let e = env () in
  let f = Environ.typing_flags e in
  flag "guard" f.check_guarded;
  flag "positive" f.check_positive;
  flag "universes" f.check_universes;
  flag "impredicative-set" f.impredicative_set;
  flag "indices-matter" f.indices_matter;
  flag "uip" f.allow_uip;
  flag "sprop" f.sprop_allowed;
  flag "rewrite-rules" (Environ.rewrite_rules_allowed e);
  flag "eliminations" f.check_eliminations

(* The query starts with -noinit. The probe subscribes before an explicit
   Prelude Require and sees successful file interning, including dependencies. *)
let interned = Hashtbl.create 127
let () =
  ignore (Feedback.add_feeder (fun event ->
    match event.Feedback.contents with
    | Feedback.FileLoaded (name, path) ->
        let files = match Hashtbl.find_opt interned name with
          | Some files -> files | None -> [] in
        if not (List.mem path files) then Hashtbl.replace interned name (path :: files)
    | _ -> ()))

let paths () =
  List.iter (fun p -> row ["loadpath"; DirPath.to_string (Loadpath.logical p);
                          Loadpath.physical p]) (Loadpath.get_load_paths ());
  Hashtbl.fold (fun name files acc ->
    List.fold_left (fun acc file -> (name, file) :: acc) acc files) interned []
  |> List.sort compare |> List.iter (fun (name, file) -> row ["intern"; name; file]);
  List.iter (fun dp ->
    let name = DirPath.to_string dp in
    match Hashtbl.find_opt interned name, Loadpath.locate_absolute_library dp with
    | Some [loaded], Ok resolved -> row ["library"; name; loaded; resolved]
    | _ -> row ["unlocated"; name])
    (Library.loaded_libraries ())

let bypasses kn f is_ind =
  let report b kind = if not b then emit "local" kind kn "" in
  report f.check_guarded "GUARD";
  report f.check_universes "UNIVERSES";
  if is_ind then report f.check_positive "POSITIVITY";
  if f.impredicative_set || f.allow_uip || not f.check_eliminations then
    row ["unsupported-flags"; KerName.to_string kn]

let extra_inductive ib =
  Array.exists (fun p -> p.mind_relies_on_indices_not_mattering) ib.mind_packets

let projection_types visit ib =
  Array.iter (fun packet ->
    match packet.mind_record with
    | PrimRecord {tys; _} -> Array.iter visit tys
    | _ -> ()) ib.mind_packets

let concrete_fields mb =
  let open Mod_declarations in
  match mod_type mb, mod_expr mb with
  | NoFunctor fields, FullStruct | NoFunctor _, Struct (_, fields) -> fields
  | _ -> raise Not_found

let int63 () = (Environ.retroknowledge (env ())).Retroknowledge.retro_int63

let registered_int63 kn =
  match int63 () with
  | Some c -> KerName.equal (constant c) kn && Environ.is_primitive_type (env ()) c
  | None -> false

(* Rocq stores every registered primitive type as Undef. Only the int63 type
   is validated here, so any other registered type is a registration gap. *)
let primitive_type c = Environ.is_primitive_type (env ()) c

let registered_primitive kn op =
  (* This one operation has only int63 operand and result registrations. *)
  match op, int63 () with
  | CPrimitives.Int63add, Some c ->
      registered_int63 (constant c) && Environ.get_primitive (env ())
        (Constant.make1 kn) = Some op
  | _ -> false

let rec inventory mp mb =
  let open Mod_declarations in
  match mod_type mb, mod_expr mb with
  | NoFunctor fields, FullStruct ->
      List.iter (fun (label, field) ->
        let kn = KerName.make mp label in
        match field with
        | SFBconst cb ->
            emit "owned" "CONSTANT" kn "";
            bypasses kn cb.const_typing_flags false;
            (match cb.const_body with
             | Undef _ when registered_int63 kn -> emit "local" "PRIMITIVE" kn "int63_type"
             | Undef _ when primitive_type (Constant.make1 kn) ->
                 row ["unsupported-dependency"; "PRIMITIVE_UNKNOWN"; KerName.to_string kn]
             | Undef _ -> emit "local" "AX_OR_ADM" kn (pp_type cb)
             | Primitive op when registered_primitive kn op ->
                 emit "local" "PRIMITIVE" kn (CPrimitives.to_string op)
             | Primitive _ -> row ["unsupported-dependency"; "PRIMITIVE_UNKNOWN"; KerName.to_string kn]
             | Symbol _ -> row ["unsupported-flags"; KerName.to_string kn]
             | _ -> ())
        | SFBmind ib ->
            emit "owned" "INDUCTIVE_BLOCK" kn "";
            bypasses kn ib.mind_typing_flags true;
            if extra_inductive ib then emit "local" "INDICES" kn ""
        | SFBmodule child -> inventory (ModPath.MPdot (mp, label)) child
        | SFBmodtype _ -> ()
        | SFBrules _ -> row ["unsupported-flags"; KerName.to_string kn])
        fields
  | _ -> row ["unsupported-inventory"; ModPath.to_string mp]

let find_target s =
  let q = Libnames.qualid_of_string s in
  let is_exact r =
    let absolute = Nametab.path_of_global r |> Libnames.string_of_path in
    String.equal s absolute
  in
  match List.filter is_exact (Nametab.locate_all q) with
  | [] -> row ["target-missing"; s]; None
  | [r] -> Some r
  | _ -> row ["target-ambiguous"; s]; None

(* Inspect the concrete declaration at its canonical path. In particular a
   sealed signature can expose an Undef where the actual body is opaque. *)
let field_at kn =
  let open Mod_declarations in
  let rec fields_at = function
    | ModPath.MPfile _ as root -> concrete_fields (Environ.lookup_module root (env ()))
    | ModPath.MPdot (parent, label) ->
        (match List.assoc label (fields_at parent) with
         | SFBmodule child -> concrete_fields child
         | _ -> raise Not_found)
    | ModPath.MPbound _ -> raise Not_found
  in
  let mp, label = KerName.repr kn in
  List.assoc label (fields_at mp)

module Seen = Set.Make (KerName)

let closure access s =
  match find_target s with
  | None -> ()
  | Some r ->
      let declaring = match r with
        | GlobRef.ConstRef c -> library (KerName.modpath (Constant.user c))
        | _ -> "" in
      row ["target"; s; KerName.to_string (subject r); declaring];
      let implementations = ref Seen.empty in
      let interfaces = ref Seen.empty in
      let report kind kn ty = emit "dependency" kind kn ty in
      let gaps = Hashtbl.create 17 in
      let incomplete reason name =
        let key = (reason, name) in
        if not (Hashtbl.mem gaps key) then begin
          Hashtbl.add gaps key ();
          row ["unsupported-dependency"; reason; name]
        end
      in
      let once visited kn inspect =
        if not (Seen.mem kn !visited) then begin
          visited := Seen.add kn !visited;
          inspect ()
        end
      in
      let with_declaration kn inspect =
        once implementations kn (fun () ->
          row ["view"; "canonical"; KerName.to_string kn];
          match field_at kn with
          | field -> inspect field
          | exception e when CErrors.noncritical e ->
              incomplete "DECLARATION_UNAVAILABLE" (KerName.to_string kn))
      in
      (* Environ looks up declarations by the user name on the reference.
         Two aliases of one implementation can expose different types or bodies. *)
      let with_visible kn available lookup inspect =
        once interfaces kn (fun () ->
          row ["view"; "visible"; KerName.to_string kn];
          let e = env () in
          (* Rocq's lookup functions raise an anomaly for absent keys.
             Private implementation fields can legitimately be absent. *)
          if available e then inspect (lookup e)
          else incomplete "VISIBLE_TYPE_UNAVAILABLE" (KerName.to_string kn))
      in
      let flags kn f is_ind =
        if not f.check_guarded then report "GUARD" kn "";
        if not f.check_universes then report "UNIVERSES" kn "";
        if is_ind && not f.check_positive then report "POSITIVITY" kn "";
        if f.impredicative_set || f.allow_uip || not f.check_eliminations then
          incomplete "FLAGS_UNKNOWN" (KerName.to_string kn)
      in
      let rec visit_term t =
        (match Constr.kind t with
         | Const (c, _) -> visit_constant c
         | Ind ((m, _), _) | Construct (((m, _), _), _) -> visit_inductive m
         | Case (ci, _, _, _, _, _, _) -> visit_inductive (fst ci.ci_ind)
         | Proj (p, _, _) -> visit_inductive (Projection.mind p)
         | Var _ | Meta _ | Evar _ -> incomplete "OPEN_TERM" s
         | Int _ -> visit_int63 s
         | Float _ | String _ | Array _ -> incomplete "PRIMITIVE_UNKNOWN" s
         | Rel _ | Sort _ | Cast _ | Prod _ | Lambda _ | LetIn _
         | App _ | Fix _ | CoFix _ -> ());
        (* This visits the stored case return, parameters, inversion indices,
           scrutinee and branches, even for an empty non-dependent match. *)
        Constr.iter visit_term t
      and visit_int63 name =
        match int63 () with
        | Some c when registered_int63 (constant c) -> visit_constant c
        | _ -> incomplete "PRIMITIVE_UNKNOWN" name
      and visit_body kn = function
        | Def t -> visit_term t
        | OpaqueDef opaque ->
            (match Global.force_proof access opaque with
             | (t, _) -> visit_term t
             | exception e when CErrors.noncritical e ->
                 incomplete "OPAQUE_BODY_UNAVAILABLE" (KerName.to_string kn))
        | Undef _ -> ()
        | Primitive op when registered_primitive kn op -> visit_int63 (KerName.to_string kn)
        | Primitive _ -> incomplete "PRIMITIVE_UNKNOWN" (KerName.to_string kn)
        | Symbol _ -> incomplete "REWRITE_SYMBOL" (KerName.to_string kn)
      and visit_constant c =
        let user = Constant.user c in
        with_visible user (Environ.mem_constant c) (Environ.lookup_constant c)
          (fun cb ->
            visit_term cb.const_type;
            (match cb.const_body with
             | Primitive _ when not (KerName.equal user (constant c)) ->
                 incomplete "PRIMITIVE_UNKNOWN" (KerName.to_string user)
             | body -> visit_body user body));
        let kn = constant c in
        with_declaration kn (function
          | SFBconst cb ->
              flags kn cb.const_typing_flags false;
              visit_term cb.const_type;
              (match cb.const_body with
               | Undef _ when registered_int63 kn -> report "PRIMITIVE" kn "int63_type"
               | Undef _ when primitive_type c -> incomplete "PRIMITIVE_UNKNOWN" (KerName.to_string kn)
               | Undef _ -> report "AX_OR_ADM" kn (pp_type cb)
               | Primitive op when registered_primitive kn op ->
                   report "PRIMITIVE" kn (CPrimitives.to_string op);
                   visit_int63 (KerName.to_string kn)
               | body -> visit_body kn body)
          | _ -> incomplete "DECLARATION_UNAVAILABLE" (KerName.to_string kn))
      and visit_block mb =
        let visit_decl = function
          | Context.Rel.Declaration.LocalAssum (_, t) -> visit_term t
          | Context.Rel.Declaration.LocalDef (_, b, t) -> visit_term t; visit_term b
        in
        List.iter visit_decl mb.mind_params_ctxt;
        Array.iter (fun p ->
          visit_term p.mind_user_arity;
          List.iter visit_decl p.mind_arity_ctxt;
          Array.iter visit_term p.mind_user_lc;
          Array.iter (fun (ctx, ty) -> List.iter visit_decl ctx; visit_term ty) p.mind_nf_lc)
          mb.mind_packets;
        (* This includes the stored types used by Environ.lookup_projection. *)
        projection_types visit_term mb
      and visit_inductive m =
        with_visible (MutInd.user m) (Environ.mem_mind m) (Environ.lookup_mind m) visit_block;
        let kn = mind m in
        with_declaration kn (function
          | SFBmind mb ->
              flags kn mb.mind_typing_flags true;
              if extra_inductive mb then report "INDICES" kn "";
              visit_block mb
          | _ -> incomplete "DECLARATION_UNAVAILABLE" (KerName.to_string kn))
      in
      (match r with
       | GlobRef.ConstRef c -> visit_constant c
       | _ -> incomplete "TARGET_NOT_CONSTANT" s)

let frame run invocation mode name observe =
  count := 0;
  row ["begin"; run; invocation; mode; name];
  observe ();
  row ["end"; run; invocation; mode; name; string_of_int (!count - 1)]

let run access run invocation mode name =
  frame run invocation mode name (fun () ->
    environment ();
    paths ();
    match mode with
    | "environment" -> ()
    | "compiler" ->
        at_exit (fun () -> frame run invocation "compiler-exit" name paths)
    | "inventory" ->
        let mp = ModPath.MPfile (dir name) in
        inventory mp (Environ.lookup_module mp (env ()))
    | "target" -> closure access name
    | _ -> failwith "unknown audit mode")

let () =
  let open Vernacextend in
  let str tail =
    TyNonTerminal (Extend.TUentry (Genarg.get_arg_tag Stdarg.wit_string), tail) in
  static_vernac_extend ~plugin:(Some "rocq-skills.audit") ~command:"RocqSkillsAudit"
    ~classifier:(fun ~atts:_ _ -> classify_as_query) ~ignore_kw:false
    [TyML (false, TyTerminal ("RocqSkillsAudit", str (str (str (str TyNil)))),
      (fun run_id invocation mode name ?loc:_ ~atts () ->
        Attributes.unsupported_attributes atts;
        Vernactypes.vtopaqueaccess
          (fun ~opaque_access -> run opaque_access run_id invocation mode name)),
      None)]
