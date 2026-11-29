// ResolveAccessors.java - differential operand resolution for map accessors
// (tools/map-analysis-pipeline.md).
//
// The site set matches the MapInventory census (slots containing a kernel value ->
// wrappers that reference a slot -> call references to a wrapper entry), so the mechanisms
// are compared site by site. Every site emits both triples:
//   bt_r4/r5/r6 - MapInventory.backtrack: 14 instructions backward to the nearest PC literal
//                 (the baseline used to build the current census);
//   df_r4..r7   - data flow: CALL/CALLIND input varnodes from HighFunction (condition A).
//                 A RAM varnode is a pool slot whose value is the slot contents;
//                 register/unique varnodes are reduced with a backward p-code slice.
// Fallback: SymbolicPropogator over instructions for varnodes not reduced by the slice.
// A stack-relative explicit axis can also be materialized by a reviewed byte-copy helper:
// the helper copies a ROM array to a local buffer and the accessor passes that buffer to the
// interpolation wrapper. Optional script arguments identify helpers with the project ABI
// r0=length, r1=destination, r2=source. In that case the resolver emits the original ROM source
// as kind copy rather than losing the axis behind a dynamic stack pointer.
// The delay slot of a call runs before the callee. The fallback and the copy match read a
// register that the slot writes at the end of the slot; backtrack takes the slot's literal or
// constant for it, or no value. The decompiler data flow follows the slot itself.
//
// GBR (condition B) is resolved locally: each function sets its own value (`ldc rN,gbr`).
// JK03A has both a RAM base (FUN_0003b75c: gbr=0xffff1dec) and a ROM base
// (gbr=0x11ebe in 0x4e2xx accessors). Both the decompiler and SymbolicPropogator can
// therefore reduce gbr from the function entry; a global register context for gbr is
// incorrect. Functions that receive gbr from their caller produce a gbr-relative operand
// (kind gbrrel).
//
// Sites outside functions: Ghidra does not define a function for a region without direct
// calls, and the decompiler cannot reach it (while backtrack works, producing bt_only).
// Such regions are recovered: the region begins with the prologue after the previous
// function's rts, and Ghidra builds its body from control flow. Under -readOnly, recovered
// definitions remain in memory. The same definition gap hides these calls from ExportGraph
// and leaves their wrappers without callers in the graph.
//
// A non-selector verdict compares the r4/r5/r6 triple, with precedence
// selector > conflict > bt_only > df_only > agree:
//   agree     - both triples produced the same values;
//   df_only   - data flow recovered a value that backtrack did not;
//   bt_only   - backtrack recovered a value that data flow did not (analysis regression);
//   conflict  - bases differ (a latent nearestLoad heuristic error in the census);
//   selector  - branching defines an argument of r4..r7, so the site has a set of tuples.
// The acceptance invariant is that data flow covers backtrack, meaning bt_only = 0. The
// invariant does not apply to selector sites: by construction, backtrack yields one literal
// and cannot fully represent a set.
//
// Operand branching (MULTIEQUAL). A conditionally selected base or axis reaches a call as
// a phi node: `if (cfg) t = A; else t = B;` gives CALL a merge with one input per incoming
// block edge instead of a single value. Reducing it to one value is fundamentally wrong:
// both tables exist, and calibration rather than analysis selects the executed one. Such a
// site emits one row per branch, with its number in the branch column.
//
// Build each tuple by index rather than by taking a Cartesian product: input i of every phi
// in one block arrives through edge i, so (r4,r5,r6,r7) for branch i is consistent.
// Cross-pairs such as a base from one branch and an axis from another do not occur in code.
// Only operand phis in the same block with equal lengths use the same edge index. Nested
// merges expand after selecting their enclosing edge, retaining the enclosing operands.
// Unknown values stay unknown on their own edge. An unaligned merge stays unknown; a
// symbolic or copy fallback cannot supply an operand whose own dependencies merge.
// An unmerged call input can supply one shared fallback to every tuple. An absent
// call input cannot use a fallback when another argument has a merged dependency.
// Arithmetic over a varying merge is not expanded into tuples. Its unknown value cannot
// use a path-global fallback, even when the merge is deeper than the reduction slice.
// Equal reduced merge inputs supply one common constant to later arithmetic.
//
// Fused entries. A library can fuse wrapper, kernel, and axis search into one self-contained
// leaf per access (1ME3B). Callers load the leaf address from a literal-pool word and jsr it,
// so the three-level census would take every caller for a wrapper and look for calls to the
// callers. The `fused` token selects the direct census: the entry is its own wrapper, the sites
// are the call references to the entry, and the slot is the pool word holding the entry
// address that the site loaded (the backtrack window), or empty when none is found.
// The registry declares such an entry with kernel == wrapper.
//
// Headless invocation:
//   -postScript ResolveAccessors.java <out_dir> <kernel_hex> [fused] [byte_copy_helper_hex ...]
// Output: accessors.<kernel>.csv, one file per census. Several table-access cores exist
// (JK03A: 0x26944 for byte axes, 0x26984 and 0x26b84 for word axes). Run the script for
// each core; the loader builds the calibration layer from all censuses together. Therefore,
// the filename identifies the core and every row carries a kernel column.
//   kernel,wrapper,slot,accessor,callsite,func,bt_r4,bt_r5,bt_r6,df_r4,df_r5,df_r6,df_r7,
//   k4,k5,k6,k7,verdict
// func: orig (function was already defined) | recovered (created here) | none.
// Source of each data-flow operand in columns k4..k7: pool (dereferenced pool slot), const,
// slice (reduced through p-code), copy (ROM source of a reviewed byte-copy into the passed stack
// buffer), sp (ROM-only SymbolicPropogator fallback), shared_copy/shared_sp (a fallback
// whose recovered call input has no merged dependencies), phi (an incoming selector edge),
// gbrrel (gbr-relative value with gbr supplied by the
// caller), dyn (not reducible), or none (no input).
//@category VQ
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.address.AddressSetView;
import ghidra.program.model.lang.Register;
import ghidra.program.model.lang.CompilerSpec;
import ghidra.program.model.data.FunctionDefinitionDataType;
import ghidra.program.model.data.ParameterDefinition;
import ghidra.program.model.data.ParameterDefinitionImpl;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionManager;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.Listing;
import ghidra.program.model.listing.Program;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.pcode.HighFunction;
import ghidra.program.model.pcode.HighFunctionDBUtil;
import ghidra.program.model.pcode.HighSymbol;
import ghidra.program.model.pcode.PcodeBlock;
import ghidra.program.model.pcode.PcodeBlockBasic;
import ghidra.program.model.pcode.PcodeOp;
import ghidra.program.model.pcode.PcodeOpAST;
import ghidra.program.model.pcode.Varnode;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.ReferenceIterator;
import ghidra.program.model.symbol.ReferenceManager;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.util.ContextEvaluatorAdapter;
import ghidra.program.util.ContextEvaluator;
import ghidra.program.util.VarnodeContext;
import ghidra.program.model.scalar.Scalar;
import ghidra.program.util.SymbolicPropogator;
import java.io.File;
import java.io.FileWriter;
import java.io.PrintWriter;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

public class ResolveAccessors extends GhidraScript {

    static final long ROM_HI = 0x180000L;
    static final int SLICE_DEPTH = 12;      // p-code reduction depth
    static final int REGION_SCAN = 4096;    // scan limit for a region outside functions

    Listing listing;
    Memory mem;
    FunctionManager fm;
    ReferenceManager rm;
    Register rGbr;
    Register[] argRegs = new Register[4];   // r4, r5, r6, r7
    Register rSp, rCopyDst, rCopySrc;       // r15, r1, r2 for reviewed byte-copy ABI
    List<Long> copyHelpers = new ArrayList<>();
    boolean lastGbrRel;                     // SP returned a gbr-relative value; gbr was not reduced

    DecompInterface ifc;
    Map<Address, HighFunction> hfCache = new HashMap<>();
    Map<Address, Map<PcodeBlockBasic, PcodeBlockBasic>> idomCache = new HashMap<>();
    Map<Address, CallPrototype> prototypeCache = new HashMap<>();
    Map<Address, boolean[]> calleeDeadArgCache = new HashMap<>();
    Map<Address, SymbolicPropogator> spCache = new HashMap<>();
    Map<Address, Address[]> regionCache = new HashMap<>();

    static class Site {
        Address wrapper, slot, at, accessor;
        Function func;
        String fsrc = "none";               // orig | recovered | none
        long[] bt = {-1, -1, -1};
        long[] df = {-1, -1, -1, -1};
        String[] kind = {"none", "none", "none", "none"};
        List<long[]> alts = new ArrayList<>();   // selector branches after the first
        List<String[]> altKinds = new ArrayList<>();
        boolean branching;                      // at least one argument has merged dependencies
        boolean[] input = new boolean[4];       // the call prototype recovers this input
        boolean[] merged = new boolean[4];      // this input's def-use graph includes a merge
    }

    public void run() throws Exception {
        String[] a = getScriptArgs();
        String outDir = a[0];
        long kernel = Long.parseLong(a[1], 16);
        int next = 2;
        boolean fused = a.length > 2 && a[2].equals("fused");
        if (fused) next = 3;
        for (int i = next; i < a.length; i++) copyHelpers.add(Long.parseLong(a[i], 16));

        listing = currentProgram.getListing();
        mem = currentProgram.getMemory();
        fm = currentProgram.getFunctionManager();
        rm = currentProgram.getReferenceManager();
        rGbr = currentProgram.getRegister("gbr");
        for (int i = 0; i < 4; i++) argRegs[i] = currentProgram.getRegister("r" + (i + 4));
        rSp = currentProgram.getRegister("r15");
        rCopyDst = currentProgram.getRegister("r1");
        rCopySrc = currentProgram.getRegister("r2");

        List<Address> slots = findSlots(kernel);
        Map<Function, Address> wrappers;
        List<Site> sites;
        if (fused) {
            Function leaf = fm.getFunctionAt(toAddr(kernel));
            if (leaf == null)
                throw new IllegalStateException("fused entry " + Long.toHexString(kernel)
                        + " is not a function entry");
            wrappers = new LinkedHashMap<>();
            wrappers.put(leaf, null);
            sites = collectSites(wrappers);
            for (Site s : sites) s.slot = poolSlot(s.at, slots);
        } else {
            wrappers = findWrappers(slots);
            sites = collectSites(wrappers);
        }
        println("VQ_RES input: mode=" + (fused ? "fused" : "wrapper") + " slots=" + slots.size()
                + " wrappers=" + wrappers.size() + " call_sites=" + sites.size()
                + " copy_helpers=" + copyHelpers.size());

        int recovered = recoverFuncs(sites);
        println("VQ_RES recovered functions: " + recovered);

        ifc = new DecompInterface();
        try {
            ifc.openProgram(currentProgram);
            prepareCallInputs(sites);
            int done = 0;
            for (Site s : sites) {
                try { s.bt = backtrack(s.at); } catch (Exception e) { /* best-effort baseline */ }
                dataflow(s);
                if (++done % 25 == 0) println("  ... " + done + "/" + sites.size());
            }
        } finally {
            ifc.dispose();
        }

        write(new File(outDir, "accessors." + Long.toHexString(kernel) + ".csv"), sites, kernel);
        summary(sites, wrappers);
    }

    // Recover functions for sites outside existing definitions. Build each body from control
    // flow beginning at the region start (the prologue after the previous function's rts).
    // A region can contain several consecutive undefined functions, so repeat passes while
    // coverage grows: every created function advances the region start to the next one.
    int recoverFuncs(List<Site> sites) {
        int made = 0;
        for (int pass = 0; pass < 16; pass++) {
            int before = made;
            for (Site s : sites) {
                if (s.func != null) continue;
                Address st = regionOf(s.at)[0];
                if (st == null || fm.getFunctionContaining(st) != null) continue;
                int tx = currentProgram.startTransaction("recover-func");
                boolean ok = false;
                try {
                    ok = createFunction(st, null) != null;
                } catch (Exception e) {
                    println("  failed to recover " + st + ": " + e);
                } finally {
                    currentProgram.endTransaction(tx, ok);
                }
                if (ok) made++;
            }
            regionCache.clear();
            for (Site s : sites) {
                if (s.func != null) continue;
                s.func = fm.getFunctionContaining(s.at);
                if (s.func != null) {
                    s.accessor = s.func.getEntryPoint();
                    s.fsrc = "recovered";
                } else {
                    s.accessor = regionOf(s.at)[0];
                }
            }
            if (made == before) break;
        }
        return made;
    }

    // 1. Slots: locations containing the kernel value (BE u32).
    List<Address> findSlots(long kernel) throws Exception {
        byte[] pat = {(byte) ((kernel >> 24) & 0xff), (byte) ((kernel >> 16) & 0xff),
                      (byte) ((kernel >> 8) & 0xff), (byte) (kernel & 0xff)};
        byte[] mask = {-1, -1, -1, -1};
        List<Address> out = new ArrayList<>();
        Address start = currentProgram.getMinAddress();
        while (true) {
            Address f = mem.findBytes(start, pat, mask, true, monitor);
            if (f == null) break;
            out.add(f);
            start = f.add(1);
        }
        return out;
    }

    // 2. Wrappers: functions that reference a slot.
    Map<Function, Address> findWrappers(List<Address> slots) {
        Map<Function, Address> out = new LinkedHashMap<>();
        for (Address slot : slots) {
            ReferenceIterator ri = rm.getReferencesTo(slot);
            while (ri.hasNext()) {
                Function wf = fm.getFunctionContaining(ri.next().getFromAddress());
                if (wf != null) out.putIfAbsent(wf, slot);
            }
        }
        return out;
    }

    // 3. Sites: call references to a wrapper entry.
    List<Site> collectSites(Map<Function, Address> wrappers) {
        List<Site> out = new ArrayList<>();
        for (Map.Entry<Function, Address> e : wrappers.entrySet()) {
            Address wentry = e.getKey().getEntryPoint();
            ReferenceIterator ri = rm.getReferencesTo(wentry);
            while (ri.hasNext()) {
                Reference r = ri.next();
                if (!r.getReferenceType().isCall()) continue;
                Site s = new Site();
                s.wrapper = wentry;
                s.slot = e.getValue();
                s.at = r.getFromAddress();
                s.func = fm.getFunctionContaining(s.at);
                if (s.func != null) { s.accessor = s.func.getEntryPoint(); s.fsrc = "orig"; }
                else s.accessor = regionOf(s.at)[0];
                out.add(s);
            }
        }
        return out;
    }

    // Fused mode: the pool word holding the entry address that the site loaded. The same
    // 14-instruction window as backtrack; a site whose register load lies further back has
    // no slot.
    Address poolSlot(Address site, List<Address> slots) {
        Instruction ins = listing.getInstructionContaining(site);
        if (ins == null) return null;
        Instruction cur = ins;
        for (int k = 0; k < 15 && cur != null; k++) {
            for (Reference r : cur.getReferencesFrom()) {
                Address to = r.getToAddress();
                if (to != null && slots.contains(to)) return to;
            }
            cur = listing.getInstructionBefore(cur.getAddress());
        }
        return null;
    }

    // Condition A: CALLIND arguments recovered by the decompiler as ordered call inputs
    // (in[1]=r4, in[2]=r5, in[3]=r6, in[4]=r7).
    void dataflow(Site s) {
        if (s.func != null) {
            HighFunction hf = highFunc(s.func);
            PcodeOpAST call = hf == null ? null : findCall(hf, s.at);
            if (call != null) {
                Varnode[] in = call.getInputs();
                for (int k = 0; k < 4 && k + 1 < in.length; k++) {
                    Long v = argValue(in[k + 1]);
                    if (v != null) { s.df[k] = v; s.kind[k] = kindOf(in[k + 1]); }
                    else s.kind[k] = "dyn";
                }
                selectorBranches(s, in, dominators(hf));
            }
        }
        // A reviewed byte-copy helper can materialize a ROM axis in a local stack buffer. The
        // interpolation call then carries only the stack pointer, so recover the byte-identical
        // ROM source before the generic SymbolicPropogator fallback classifies it as dynamic.
        for (int k = 0; k < 3; k++) {
            if (s.df[k] != -1 || !fallbackAllowed(s, k)) continue;
            Long v = copiedRomSource(s, argRegs[k]);
            if (v != null) fallback(s, k, v, "copy");
        }
        // Fallback for varnodes not reduced by the slice. When a callee prototype omits an
        // argument on a branching site, only a literal load inside the call's own basic block
        // (after the merge) is proven path-independent.
        for (int k = 0; k < 4; k++) {
            if (s.df[k] != -1) continue;
            if (!fallbackAllowed(s, k)) {
                if (!calleeIgnoresArg(s.wrapper, k)) {
                    Long local = localBlockLiteral(s, argRegs[k]);
                    if (local != null) fallback(s, k, local, "sp");
                }
                continue;
            }
            lastGbrRel = false;
            Long v = propagated(s, argRegs[k]);
            if (v != null) fallback(s, k, v, "sp");
            else if (lastGbrRel) s.kind[k] = "gbrrel";
        }
    }

    static class CallPrototype {
        final FunctionDefinitionDataType signature;
        final int registers;

        CallPrototype(FunctionDefinitionDataType signature, int registers) {
            this.signature = signature;
            this.registers = registers;
        }
    }

    // The independent callee body establishes a contiguous r4..r7 input prefix
    // followed by parameters in standard stack storage.
    CallPrototype calleePrototype(Address entry) throws Exception {
        if (prototypeCache.containsKey(entry)) return prototypeCache.get(entry);
        CallPrototype result = null;
        Function callee = fm.getFunctionAt(entry);
        HighFunction high = callee == null ? null : highFunc(callee);
        if (high != null && !callee.hasCustomVariableStorage()
                && !high.getFunctionPrototype().isVarArg()) {
            int count = high.getFunctionPrototype().getNumParams();
            String convention = high.getFunctionPrototype().getModelName();
            ParameterDefinition[] parameters = new ParameterDefinition[count];
            boolean compatible = count != 0 && convention != null
                    && !CompilerSpec.isUnknownCallingConvention(convention);
            for (int p = 0; p < count; p++) {
                HighSymbol parameter = high.getFunctionPrototype().getParam(p);
                if (parameter == null) { compatible = false; break; }
                if (parameter.getStorage().isAutoStorage()) compatible = false;
                Varnode[] storage = parameter.getStorage().getVarnodes();
                if (p < 4) {
                    Register register = argRegs[p];
                    if (storage.length != 1 || register == null
                            || !storage[0].getAddress().equals(register.getAddress())
                            || storage[0].getSize() * 8 != register.getBitLength()) compatible = false;
                } else if (!parameter.getStorage().isStackStorage()) compatible = false;
                parameters[p] = new ParameterDefinitionImpl(parameter.getName(), parameter.getDataType(), null);
            }
            if (compatible) {
                FunctionDefinitionDataType signature = new FunctionDefinitionDataType(
                        "census_" + Long.toHexString(entry.getOffset()), currentProgram.getDataTypeManager());
                signature.setArguments(parameters);
                signature.setReturnType(high.getFunctionPrototype().getReturnType());
                signature.setCallingConvention(convention);
                result = new CallPrototype(signature, Math.min(4, count));
            }
        }
        prototypeCache.put(entry, result);
        return result;
    }

    // Refine only a missing input of a known target. Existing call overrides remain
    // authoritative. The normal export runs read-only, so these analysis overrides
    // are discarded with the in-memory program after the census.
    boolean refineCallInputs(Site site, PcodeOp call) throws Exception {
        if (site.func == null || site.wrapper == null || call == null) return false;
        CallPrototype prototype = calleePrototype(site.wrapper);
        if (prototype == null || call.getNumInputs() - 1 >= prototype.registers) return false;
        for (Symbol symbol : currentProgram.getSymbolTable().getSymbols(site.at))
            if (symbol.getParentNamespace().getName().equals("override")) return false;
        int transaction = currentProgram.startTransaction("census-call-inputs");
        boolean success = false;
        try {
            HighFunctionDBUtil.writeOverride(site.func, site.at, prototype.signature);
            success = true;
        } finally {
            currentProgram.endTransaction(transaction, success);
        }
        hfCache.remove(site.func.getEntryPoint());
        ifc.flushCache();
        return true;
    }

    void prepareCallInputs(List<Site> sites) throws Exception {
        int refined = 0;
        for (Site site : sites) {
            if (site.func == null) continue;
            HighFunction high = highFunc(site.func);
            if (high != null && refineCallInputs(site, findCall(high, site.at))) refined++;
        }
        println("VQ_RES refined call input prototypes: " + refined);
    }

    boolean fallbackAllowed(Site site, int argument) {
        return site.input[argument] ? !site.merged[argument] : !site.branching;
    }

    // A recovered unmerged input denotes the same value on every selector edge.
    // Keep its provenance distinct from an unqualified path-global fallback.
    void fallback(Site site, int argument, long value, String kind) {
        String source = site.branching ? "shared_" + kind : kind;
        site.df[argument] = value;
        site.kind[argument] = source;
        for (int i = 0; i < site.alts.size(); i++) {
            site.alts.get(i)[argument] = value;
            site.altKinds.get(i)[argument] = source;
        }
    }

    static long widthMask(int bytes) {
        return bytes >= 8 ? -1L : (1L << (bytes * 8)) - 1;
    }

    static class Dependency {
        final Varnode node;
        final long bits;

        Dependency(Varnode node, long bits) {
            this.node = node;
            this.bits = bits;
        }
    }

    // Inspect relevant bits of the finite def-use graph independently of slice depth.
    // A discarded part of PIECE cannot make the selected subregister path-dependent.
    // Arithmetic remains conservative because carries can depend on other input bits.
    boolean hasMerge(Varnode node) {
        List<Dependency> pending = new ArrayList<>();
        Map<Varnode, Long> seen = new IdentityHashMap<>();
        if (node != null) pending.add(new Dependency(node, widthMask(node.getSize())));
        while (!pending.isEmpty()) {
            Dependency request = pending.remove(pending.size() - 1);
            Varnode next = request.node;
            long previous = seen.getOrDefault(next, 0L);
            long bits = request.bits & widthMask(next.getSize()) & ~previous;
            if (bits == 0) continue;
            seen.put(next, previous | bits);
            PcodeOp op = next.getDef();
            if (op == null) continue;
            if (op.getOpcode() == PcodeOp.MULTIEQUAL) return true;
            Varnode first = op.getNumInputs() == 0 ? null : op.getInput(0);
            switch (op.getOpcode()) {
                case PcodeOp.COPY:
                case PcodeOp.CAST:
                case PcodeOp.INT_ZEXT:
                    pending.add(new Dependency(first, bits & widthMask(first.getSize())));
                    continue;
                case PcodeOp.INT_SEXT:
                    long inputBits = widthMask(first.getSize());
                    long needed = bits & inputBits;
                    if ((bits & ~inputBits) != 0) needed |= 1L << (first.getSize() * 8 - 1);
                    pending.add(new Dependency(first, needed));
                    continue;
                case PcodeOp.SUBPIECE:
                    Varnode offset = op.getInput(1);
                    if (offset.isConstant() && offset.getOffset() >= 0
                            && offset.getOffset() < first.getSize()) {
                        pending.add(new Dependency(first, bits << (offset.getOffset() * 8)));
                        continue;
                    }
                    break;
                case PcodeOp.PIECE:
                    Varnode low = op.getInput(1);
                    pending.add(new Dependency(low, bits & widthMask(low.getSize())));
                    if (low.getSize() < 8)
                        pending.add(new Dependency(first, bits >>> (low.getSize() * 8)));
                    continue;
                default:
                    break;
            }
            for (Varnode input : op.getInputs())
                if (input != null) pending.add(new Dependency(input, widthMask(input.getSize())));
        }
        return false;
    }

    static class Selection {
        final int edge;
        final int count;

        Selection(int edge, int count) {
            this.edge = edge;
            this.count = count;
        }
    }

    PcodeBlockBasic parent(PcodeOp op) {
        return op instanceof PcodeOpAST ? ((PcodeOpAST) op).getParent() : null;
    }

    // Follow already selected edges before looking for the next nested merge. Each operand
    // must enter that merge through the same outer path; an unrelated phi is never joined.
    PcodeOp nextPhi(Varnode node, Map<PcodeBlockBasic, Selection> path, int depth) {
        if (node == null || depth > SLICE_DEPTH) return null;
        PcodeOp op = node.getDef();
        if (op == null) return null;
        if (op.getOpcode() == PcodeOp.MULTIEQUAL) {
            Selection selected = path.get(parent(op));
            if (selected == null || selected.count != op.getNumInputs()) return op;
            return nextPhi(op.getInput(selected.edge), path, depth + 1);
        }
        switch (op.getOpcode()) {
            case PcodeOp.COPY:
            case PcodeOp.CAST:
            case PcodeOp.SUBPIECE:
            case PcodeOp.INT_ZEXT:
            case PcodeOp.INT_SEXT:
                return nextPhi(op.getInput(0), path, depth + 1);
            default:
                return null;
        }
    }

    // Check whether any selector branch below `node` can reduce to a concrete value within
    // SLICE_DEPTH. A merged operand whose branches are all dynamic (e.g., runtime arithmetic
    // through a deep diamond CFG) always yields -1 and need not be expanded as an anchor.
    boolean hasKnownBranch(Varnode node, int depth, Set<Varnode> active,
            Map<Varnode, Integer> yesAt, Map<Varnode, Integer> noAt) {
        if (node == null || depth > SLICE_DEPTH) return false;
        Integer yes = yesAt.get(node);
        if (yes != null && depth <= yes) return true;
        Integer no = noAt.get(node);
        if (no != null && depth >= no) return false;
        if (!active.add(node)) return false;
        boolean found = false;
        try {
            PcodeOp op = node.getDef();
            if (op == null) {
                found = eval(node, depth + 1) != null;
            } else if (op.getOpcode() == PcodeOp.MULTIEQUAL) {
                for (Varnode input : op.getInputs()) {
                    if (hasKnownBranch(input, depth + 1, active, yesAt, noAt)) {
                        found = true;
                        break;
                    }
                }
            } else {
                switch (op.getOpcode()) {
                    case PcodeOp.COPY:
                    case PcodeOp.CAST:
                    case PcodeOp.INT_ZEXT:
                    case PcodeOp.INT_SEXT:
                        found = hasKnownBranch(op.getInput(0), depth + 1, active, yesAt, noAt);
                        break;
                    case PcodeOp.SUBPIECE:
                        Long offset = eval(op.getInput(1), depth + 1);
                        if (offset != null && offset >= 0 && offset < 4)
                            found = hasKnownBranch(op.getInput(0), depth + 1, active, yesAt, noAt);
                        break;
                    default:
                        found = eval(node, depth + 1) != null;
                        break;
                }
            }
        } finally {
            active.remove(node);
        }
        if (found) yesAt.put(node, yes == null ? depth : Math.max(yes, depth));
        else noAt.put(node, no == null ? depth : Math.min(no, depth));
        return found;
    }

    void collectReachablePhis(Varnode node, int depth, Map<Varnode, Integer> seenAt,
            Map<PcodeBlockBasic, List<PcodeOp>> phisByBlock) {
        if (node == null || depth > SLICE_DEPTH) return;
        Integer prev = seenAt.get(node);
        if (prev != null && depth >= prev) return;
        seenAt.put(node, depth);
        PcodeOp op = node.getDef();
        if (op == null) return;
        if (op.getOpcode() == PcodeOp.MULTIEQUAL) {
            PcodeBlockBasic block = parent(op);
            if (block != null) {
                List<PcodeOp> list = phisByBlock.computeIfAbsent(block, k -> new ArrayList<>());
                if (!list.contains(op)) list.add(op);
            }
            for (Varnode input : op.getInputs())
                collectReachablePhis(input, depth + 1, seenAt, phisByBlock);
            return;
        }
        switch (op.getOpcode()) {
            case PcodeOp.COPY:
            case PcodeOp.CAST:
            case PcodeOp.SUBPIECE:
            case PcodeOp.INT_ZEXT:
            case PcodeOp.INT_SEXT:
                collectReachablePhis(op.getInput(0), depth + 1, seenAt, phisByBlock);
                break;
            default:
                break;
        }
    }

    boolean equivalentEdge(PcodeBlockBasic block, int count, int prev, int edge,
            Map<PcodeBlockBasic, List<PcodeOp>> phisByBlock) {
        List<PcodeOp> phis = phisByBlock.get(block);
        if (phis == null) return false;
        for (PcodeOp phi : phis) {
            if (phi.getNumInputs() != count) continue;
            if (phi.getInput(prev) != phi.getInput(edge)) return false;
        }
        return true;
    }

    static class BranchPredicate {
        final String key;
        final boolean truth;

        BranchPredicate(String key, boolean truth) {
            this.key = key;
            this.truth = truth;
        }
    }

    Map<PcodeBlockBasic, PcodeBlockBasic> dominators(HighFunction hf) {
        if (hf == null) return null;
        Function func = hf.getFunction();
        Address entryKey = func == null ? null : func.getEntryPoint();
        if (entryKey != null && idomCache.containsKey(entryKey)) return idomCache.get(entryKey);
        List<PcodeBlockBasic> blocks = hf.getBasicBlocks();
        if (blocks == null || blocks.isEmpty()) return null;
        List<PcodeBlockBasic> postorder = new ArrayList<>();
        Set<PcodeBlockBasic> visited = java.util.Collections.newSetFromMap(new IdentityHashMap<>());
        List<PcodeBlockBasic> roots = new ArrayList<>();
        for (PcodeBlockBasic b : blocks) if (b.getInSize() == 0) roots.add(b);
        if (roots.isEmpty()) roots.add(blocks.get(0));
        for (PcodeBlockBasic root : roots) dfsPostorder(root, visited, postorder);
        for (PcodeBlockBasic b : blocks) if (!visited.contains(b)) dfsPostorder(b, visited, postorder);
        List<PcodeBlockBasic> rpo = new ArrayList<>(postorder.size());
        Map<PcodeBlockBasic, Integer> rpoNum = new IdentityHashMap<>();
        for (int i = postorder.size() - 1; i >= 0; i--) {
            PcodeBlockBasic b = postorder.get(i);
            rpoNum.put(b, rpo.size());
            rpo.add(b);
        }
        Map<PcodeBlockBasic, PcodeBlockBasic> idom = new IdentityHashMap<>();
        for (PcodeBlockBasic root : roots) idom.put(root, root);
        boolean changed = true;
        while (changed) {
            changed = false;
            for (PcodeBlockBasic b : rpo) {
                if (idom.get(b) == b) continue;
                PcodeBlockBasic nextIdom = null;
                for (int i = 0; i < b.getInSize(); i++) {
                    PcodeBlock raw = b.getIn(i);
                    if (!(raw instanceof PcodeBlockBasic)) continue;
                    PcodeBlockBasic p = (PcodeBlockBasic) raw;
                    if (!idom.containsKey(p)) continue;
                    nextIdom = nextIdom == null ? p : intersectIdom(p, nextIdom, idom, rpoNum);
                }
                if (nextIdom != null && idom.get(b) != nextIdom) {
                    idom.put(b, nextIdom);
                    changed = true;
                }
            }
        }
        if (entryKey != null) idomCache.put(entryKey, idom);
        return idom;
    }

    void dfsPostorder(PcodeBlockBasic b, Set<PcodeBlockBasic> visited, List<PcodeBlockBasic> postorder) {
        if (!visited.add(b)) return;
        for (int i = 0; i < b.getOutSize(); i++) {
            PcodeBlock raw = b.getOut(i);
            if (raw instanceof PcodeBlockBasic) dfsPostorder((PcodeBlockBasic) raw, visited, postorder);
        }
        postorder.add(b);
    }

    PcodeBlockBasic intersectIdom(PcodeBlockBasic a, PcodeBlockBasic b,
            Map<PcodeBlockBasic, PcodeBlockBasic> idom, Map<PcodeBlockBasic, Integer> rpoNum) {
        PcodeBlockBasic f1 = a, f2 = b;
        int guard = 0;
        while (f1 != f2 && ++guard < 4096) {
            while (rpoNum.get(f1) > rpoNum.get(f2)) {
                PcodeBlockBasic next = idom.get(f1);
                if (next == null || next == f1) return f2;
                f1 = next;
            }
            while (rpoNum.get(f2) > rpoNum.get(f1)) {
                PcodeBlockBasic next = idom.get(f2);
                if (next == null || next == f2) return f1;
                f2 = next;
            }
        }
        return f1;
    }

    String predicateKey(Varnode v, int depth) {
        if (v == null || depth > SLICE_DEPTH) return null;
        if (v.isConstant()) return "C:" + (v.getOffset() & 0xFFFFFFFFL);
        PcodeOp def = v.getDef();
        if (def == null) {
            if (isRam(v) && (v.getAddress().getOffset() & 0xFFFFFFFFL) < ROM_HI)
                return "R:" + (v.getAddress().getOffset() & 0xFFFFFFFFL) + ":" + v.getSize();
            return "V:" + System.identityHashCode(v);
        }
        switch (def.getOpcode()) {
            case PcodeOp.COPY:
            case PcodeOp.CAST:
            case PcodeOp.INT_ZEXT:
            case PcodeOp.INT_SEXT:
                return predicateKey(def.getInput(0), depth + 1);
            case PcodeOp.SUBPIECE:
                if (def.getInput(1).isConstant() && def.getInput(1).getOffset() == 0)
                    return predicateKey(def.getInput(0), depth + 1);
                return "V:" + System.identityHashCode(v);
            case PcodeOp.INT_AND:
            case PcodeOp.INT_OR:
            case PcodeOp.INT_XOR:
            case PcodeOp.INT_EQUAL:
            case PcodeOp.INT_NOTEQUAL:
            case PcodeOp.INT_LESS:
            case PcodeOp.INT_SLESS:
            case PcodeOp.INT_LESSEQUAL:
            case PcodeOp.INT_SLESSEQUAL:
                String k0 = predicateKey(def.getInput(0), depth + 1);
                String k1 = predicateKey(def.getInput(1), depth + 1);
                if (k0 == null || k1 == null) return "V:" + System.identityHashCode(v);
                return "OP" + def.getOpcode() + "(" + k0 + "," + k1 + ")";
            case PcodeOp.LOAD:
                Long addr = eval(def.getInput(1), depth + 1);
                if (addr != null && (addr & 0xFFFFFFFFL) < ROM_HI)
                    return "R:" + (addr & 0xFFFFFFFFL) + ":" + v.getSize();
                return "V:" + System.identityHashCode(v);
            default:
                return "V:" + System.identityHashCode(v);
        }
    }

    BranchPredicate canonicalCondition(Varnode cond, boolean truth, int depth) {
        if (cond == null || depth > SLICE_DEPTH) return null;
        PcodeOp def = cond.getDef();
        if (def != null) {
            switch (def.getOpcode()) {
                case PcodeOp.COPY:
                case PcodeOp.CAST:
                case PcodeOp.INT_ZEXT:
                case PcodeOp.INT_SEXT:
                    return canonicalCondition(def.getInput(0), truth, depth + 1);
                case PcodeOp.SUBPIECE:
                    if (def.getInput(1).isConstant() && def.getInput(1).getOffset() == 0)
                        return canonicalCondition(def.getInput(0), truth, depth + 1);
                    break;
                case PcodeOp.BOOL_NEGATE:
                    return canonicalCondition(def.getInput(0), !truth, depth + 1);
                case PcodeOp.INT_EQUAL:
                    if (def.getInput(1).isConstant() && def.getInput(1).getOffset() == 0)
                        return canonicalCondition(def.getInput(0), !truth, depth + 1);
                    if (def.getInput(0).isConstant() && def.getInput(0).getOffset() == 0)
                        return canonicalCondition(def.getInput(1), !truth, depth + 1);
                    break;
                case PcodeOp.INT_NOTEQUAL:
                    if (def.getInput(1).isConstant() && def.getInput(1).getOffset() == 0)
                        return canonicalCondition(def.getInput(0), truth, depth + 1);
                    if (def.getInput(0).isConstant() && def.getInput(0).getOffset() == 0)
                        return canonicalCondition(def.getInput(1), truth, depth + 1);
                    break;
                default:
                    break;
            }
        }
        String key = predicateKey(cond, depth);
        return key == null ? null : new BranchPredicate(key, truth);
    }

    boolean addBranchPredicate(PcodeBlockBasic from, PcodeBlockBasic to, Map<String, Boolean> out) {
        if (from == null || to == null || from.getOutSize() != 2) return true;
        PcodeOp last = from.getLastOp();
        if (last == null || last.getOpcode() != PcodeOp.CBRANCH || last.getNumInputs() < 2) return true;
        PcodeBlock t = from.getTrueOut(), f = from.getFalseOut();
        if (t == f) return true;
        BranchPredicate p = null;
        if (to == t) p = canonicalCondition(last.getInput(1), true, 0);
        else if (to == f) p = canonicalCondition(last.getInput(1), false, 0);
        if (p != null) {
            Boolean existing = out.get(p.key);
            if (existing != null && existing.booleanValue() != p.truth) return false;
            out.put(p.key, p.truth);
        }
        return true;
    }

    // Collect branch predicates that every path entering `block` via `edge` must satisfy:
    // the direct CBRANCH edge (if any) plus every single-predecessor CBRANCH on the dominator
    // chain of the incoming predecessor block. Returns null if the edge's own dominator chain
    // contains contradictory branch predicates (infeasible path).
    Map<String, Boolean> edgePredicates(PcodeBlockBasic block, int edge,
            Map<PcodeBlockBasic, PcodeBlockBasic> idom) {
        Map<String, Boolean> out = new LinkedHashMap<>();
        if (block == null || edge < 0 || edge >= block.getInSize()) return out;
        PcodeBlock raw = block.getIn(edge);
        if (!(raw instanceof PcodeBlockBasic)) return out;
        PcodeBlockBasic pred = (PcodeBlockBasic) raw;
        if (!addBranchPredicate(pred, block, out)) return null;
        Set<PcodeBlockBasic> seen = java.util.Collections.newSetFromMap(new IdentityHashMap<>());
        PcodeBlockBasic cur = pred;
        while (cur != null && seen.add(cur)) {
            if (cur.getInSize() == 1 && cur.getIn(0) instanceof PcodeBlockBasic) {
                if (!addBranchPredicate((PcodeBlockBasic) cur.getIn(0), cur, out)) return null;
            }
            PcodeBlockBasic next = idom == null ? null : idom.get(cur);
            if (next == null || next == cur) break;
            cur = next;
        }
        return out;
    }

    void selectorBranches(Site s, Varnode[] in) {
        selectorBranches(s, in, null);
    }

    // Expand aligned merges recursively, preserving the choices at every enclosing block.
    // The first tuple occupies df/kind; distinct remaining tuples occupy alts/altKinds.
    void selectorBranches(Site s, Varnode[] in, Map<PcodeBlockBasic, PcodeBlockBasic> idom) {
        for (int k = 0; k < 4 && k + 1 < in.length; k++) {
            s.input[k] = in[k + 1] != null;
            boolean merged = hasMerge(in[k + 1]);
            if (merged) s.branching = true;
            s.merged[k] = s.df[k] == -1 && merged;
        }
        if (!s.branching) return;
        boolean[] initialBlocked = new boolean[4];
        Map<Varnode, Integer> yesAt = new IdentityHashMap<>();
        Map<Varnode, Integer> noAt = new IdentityHashMap<>();
        Set<Varnode> active = java.util.Collections.newSetFromMap(new IdentityHashMap<>());
        Map<PcodeBlockBasic, List<PcodeOp>> phisByBlock = new IdentityHashMap<>();
        Map<Varnode, Integer> seenAt = new IdentityHashMap<>();
        for (int k = 0; k < 4 && k + 1 < in.length; k++) {
            if (!s.merged[k]) continue;
            if (!hasKnownBranch(in[k + 1], 0, active, yesAt, noAt)) {
                initialBlocked[k] = true;
            } else {
                collectReachablePhis(in[k + 1], 0, seenAt, phisByBlock);
            }
        }
        List<long[]> uniq = new ArrayList<>();
        expandSelectors(s, in, initialBlocked, new IdentityHashMap<>(), phisByBlock, idom,
                new HashMap<>(), uniq);
        if (uniq.isEmpty()) return;
        for (int k = 0; k < 4; k++) {
            if (!s.merged[k]) continue;
            s.df[k] = uniq.get(0)[k];
            s.kind[k] = s.df[k] == -1 ? "dyn" : "phi";
        }
        for (int i = 1; i < uniq.size(); i++) {
            long[] values = uniq.get(i);
            String[] kinds = s.kind.clone();
            for (int k = 0; k < 4; k++)
                if (s.merged[k]) kinds[k] = values[k] == -1 ? "dyn" : "phi";
            s.alts.add(values);
            s.altKinds.add(kinds);
        }
    }

    void expandSelectors(Site site, Varnode[] in, boolean[] blocked,
            Map<PcodeBlockBasic, Selection> path,
            Map<PcodeBlockBasic, List<PcodeOp>> phisByBlock,
            Map<PcodeBlockBasic, PcodeBlockBasic> idom,
            Map<String, Boolean> assumed, List<long[]> uniq) {
        PcodeOp[] pending = new PcodeOp[4];
        PcodeOp anchor = null;
        for (int k = 0; k < 4 && k + 1 < in.length; k++) {
            if (blocked[k] || !site.merged[k]) continue;
            pending[k] = nextPhi(in[k + 1], path, 0);
            if (anchor == null && pending[k] != null && parent(pending[k]) != null
                    && !path.containsKey(parent(pending[k])) && pending[k].getNumInputs() >= 2)
                anchor = pending[k];
        }
        if (anchor != null) {
            boolean[] narrowed = blocked.clone();
            for (int k = 0; k < 4; k++)
                if (pending[k] != null && (parent(pending[k]) != parent(anchor)
                        || pending[k].getNumInputs() != anchor.getNumInputs())) narrowed[k] = true;
            PcodeBlockBasic block = parent(anchor);
            int count = anchor.getNumInputs();
            List<Integer> feasible = new ArrayList<>();
            List<Map<String, Boolean>> edgeConds = new ArrayList<>();
            for (int edge = 0; edge < count; edge++) {
                Map<String, Boolean> req = edgePredicates(block, edge, idom);
                if (req == null) continue;
                boolean conflict = false;
                for (Map.Entry<String, Boolean> e : req.entrySet()) {
                    Boolean held = assumed.get(e.getKey());
                    if (held != null && !held.equals(e.getValue())) {
                        conflict = true;
                        break;
                    }
                }
                if (conflict) continue;
                boolean dupEdge = false;
                for (int i = 0; i < feasible.size(); i++) {
                    if (equivalentEdge(block, count, feasible.get(i), edge, phisByBlock)
                            && edgeConds.get(i).equals(req)) {
                        dupEdge = true;
                        break;
                    }
                }
                if (dupEdge) continue;
                feasible.add(edge);
                edgeConds.add(req);
            }
            for (int i = 0; i < feasible.size(); i++) {
                int edge = feasible.get(i);
                Map<String, Boolean> req = edgeConds.get(i);
                List<String> added = new ArrayList<>();
                for (Map.Entry<String, Boolean> e : req.entrySet()) {
                    if (!assumed.containsKey(e.getKey())) {
                        assumed.put(e.getKey(), e.getValue());
                        added.add(e.getKey());
                    }
                }
                path.put(block, new Selection(edge, count));
                expandSelectors(site, in, narrowed, path, phisByBlock, idom, assumed, uniq);
                path.remove(block);
                for (String key : added) assumed.remove(key);
            }
            return;
        }
        long[] values = site.df.clone();
        for (int k = 0; k < 4 && k + 1 < in.length; k++) {
            if (!site.merged[k]) continue;
            Long value = blocked[k] ? null : branchValue(in[k + 1], path, 0);
            values[k] = value == null ? -1 : value & 0xffffffffL;
        }
        for (long[] u : uniq)
            if (java.util.Arrays.equals(u, values)) return;
        if (uniq.size() >= 4096)
            throw new IllegalStateException("selector exceeds 4096 distinct tuples at " + site.at);
        uniq.add(values);
    }

    // Reduce transfers after choosing all enclosing merge edges. Arithmetic over a merge
    // remains outside the selector contract and cannot borrow a propagated value.
    Long branchValue(Varnode node, Map<PcodeBlockBasic, Selection> path, int depth) {
        if (node == null || depth > SLICE_DEPTH) return null;
        PcodeOp op = node.getDef();
        if (op == null) return eval(node, depth + 1);
        if (op.getOpcode() == PcodeOp.MULTIEQUAL) {
            Selection selected = path.get(parent(op));
            if (selected == null || selected.count != op.getNumInputs()) return null;
            return branchValue(op.getInput(selected.edge), path, depth + 1);
        }
        switch (op.getOpcode()) {
            case PcodeOp.COPY:
            case PcodeOp.CAST:
            case PcodeOp.INT_ZEXT:
            case PcodeOp.INT_SEXT:
            case PcodeOp.SUBPIECE:
                return transferValue(op, branchValue(op.getInput(0), path, depth + 1), depth);
            default:
                return eval(node, depth + 1);
        }
    }

    Long transferValue(PcodeOp op, Long value, int depth) {
        if (value == null) return null;
        int bits = Math.min(32, op.getInput(0).getSize() * 8);
        switch (op.getOpcode()) {
            case PcodeOp.COPY:
            case PcodeOp.CAST:
            case PcodeOp.INT_ZEXT:
                value &= bits == 32 ? 0xFFFFFFFFL : (1L << bits) - 1;
                break;
            case PcodeOp.INT_SEXT:
                value = (value << (64 - bits)) >> (64 - bits);
                break;
            case PcodeOp.SUBPIECE:
                Long offset = eval(op.getInput(1), depth + 1);
                if (offset == null || offset < 0 || offset >= 4) return null;
                value >>>= offset * 8;
                break;
            default:
                return null;
        }
        int width = Math.min(32, op.getOutput().getSize() * 8);
        return value & (width == 32 ? 0xFFFFFFFFL : (1L << width) - 1);
    }

    // Call argument value: a RAM varnode is a cell (pool slot) whose value is its contents;
    // a constant is used directly; register/unique varnodes use backward-slice reduction.
    Long argValue(Varnode vn) {
        if (vn == null) return null;
        if (vn.isConstant()) return vn.getOffset() & 0xFFFFFFFFL;
        if (isRam(vn)) return readWord(vn.getAddress(), vn.getSize());
        Long v = eval(vn, 0);
        return v == null ? null : (v & 0xFFFFFFFFL);
    }

    String kindOf(Varnode vn) {
        if (vn.isConstant()) return "const";
        if (isRam(vn)) return "pool";
        return "slice";
    }

    // Backward-slice reduction follows define-use chains from register/unique varnodes to a
    // constant. gbr needs no special case because the function sets it with ldc and its
    // definition reduces through the common path.
    Long eval(Varnode vn, int depth) {
        if (vn == null || depth > SLICE_DEPTH) return null;
        if (vn.isConstant()) return vn.getOffset();
        if (isRam(vn)) return readWord(vn.getAddress(), vn.getSize());
        PcodeOp d = vn.getDef();
        return d == null ? null : evalOp(d, depth + 1);
    }

    Long evalOp(PcodeOp op, int depth) {
        Long a, b, c;
        switch (op.getOpcode()) {
            case PcodeOp.COPY:
            case PcodeOp.CAST:
            case PcodeOp.INT_ZEXT:
            case PcodeOp.INT_SEXT:
            case PcodeOp.SUBPIECE:
                return transferValue(op, eval(op.getInput(0), depth), depth);
            case PcodeOp.MULTIEQUAL:
                Long common = null;
                for (Varnode input : op.getInputs()) {
                    Long value = eval(input, depth);
                    if (value == null) return null;
                    value &= widthMask(op.getOutput().getSize());
                    if (common != null && !common.equals(value)) return null;
                    common = value;
                }
                return common;
            case PcodeOp.INT_ADD:
            case PcodeOp.PTRSUB:                 // &global: address, not contents
                a = eval(op.getInput(0), depth); b = eval(op.getInput(1), depth);
                return (a == null || b == null) ? null : a + b;
            case PcodeOp.INT_SUB:
                a = eval(op.getInput(0), depth); b = eval(op.getInput(1), depth);
                return (a == null || b == null) ? null : a - b;
            case PcodeOp.INT_MULT:
                a = eval(op.getInput(0), depth); b = eval(op.getInput(1), depth);
                return (a == null || b == null) ? null : a * b;
            case PcodeOp.INT_LEFT:
                a = eval(op.getInput(0), depth); b = eval(op.getInput(1), depth);
                return (a == null || b == null) ? null : a << b;
            case PcodeOp.PTRADD:                 // base + index*size
                a = eval(op.getInput(0), depth); b = eval(op.getInput(1), depth);
                c = eval(op.getInput(2), depth);
                return (a == null || b == null || c == null) ? null : a + b * c;
            case PcodeOp.LOAD:
                a = eval(op.getInput(1), depth);
                if (a == null) return null;
                return readWord(toAddr(a & 0xFFFFFFFFL), op.getOutput().getSize());
            default:
                return null;                     // INDIRECT and others: not one value
        }
    }

    // Fallback: register value at the site address from symbolic propagation. A
    // register-relative result means the caller supplies the base (for gbr, condition B
    // beyond the function). No concrete value exists, so mark the site gbrrel instead of
    // dropping it.
    Long propagated(Site s, Register reg) {
        if (reg == null) return null;
        SymbolicPropogator sp = propagator(s);
        if (sp == null) return null;
        Arg v = argumentValue(sp, s.at, reg);
        if (v == null) return null;
        if (v.rel != null) {
            if (rGbr != null && rGbr.getName().equals(v.rel.getName())) lastGbrRel = true;
            return null;
        }
        return v.value & 0xFFFFFFFFL;
    }

    // Recover the ROM source of a local buffer populated by a reviewed byte-copy helper.
    // Both the lookup argument and helper destination must be the same offset from the same
    // incoming stack register. The nearest preceding matching copy wins. Restricting helpers to
    // explicit script arguments prevents an arbitrary r1/r2 call from being treated as memcpy.
    Long copiedRomSource(Site s, Register operand) {
        if (copyHelpers.isEmpty() || s.func == null || operand == null || rSp == null
                || rCopyDst == null || rCopySrc == null) return null;
        SymbolicPropogator sp = propagator(s);
        if (sp == null) return null;
        Arg wanted = argumentValue(sp, s.at, operand);
        if (!relativeTo(wanted, rSp)) return null;

        Long found = null;
        Iterator<Instruction> ii = listing.getInstructions(s.func.getBody(), true).iterator();
        while (ii.hasNext()) {
            Instruction ins = ii.next();
            if (ins.getAddress().compareTo(s.at) >= 0) break;
            if (!ins.getFlowType().isCall() || !isCopyHelperCall(ins)) continue;
            Arg dst = argumentValue(sp, ins.getAddress(), rCopyDst);
            if (!sameRelative(wanted, dst)) continue;
            Arg src = argumentValue(sp, ins.getAddress(), rCopySrc);
            if (src == null || src.rel != null) continue;
            long v = src.value & 0xFFFFFFFFL;
            Address a = toAddr(v);
            if (v < ROM_HI && a != null && mem.contains(a)) found = v;
        }
        return found;
    }

    // A register value: a constant, or an offset from the incoming value of `rel`.
    static class Arg {
        final Register rel;
        final long value;

        Arg(Register rel, long value) {
            this.rel = rel;
            this.value = value;
        }
    }

    Arg arg(SymbolicPropogator.Value v) {
        if (v == null) return null;
        return new Arg(v.isRegisterRelativeValue() ? v.getRelativeRegister() : null, v.getValue());
    }

    // The delay slot of the call at `call`, or null. On SH-2E the slot runs before the
    // callee, so a register that it writes reaches the callee with the slot's value.
    Instruction delaySlot(Address call) {
        Instruction ins = listing.getInstructionAt(call);
        if (ins == null || ins.getDelaySlotDepth() == 0) return null;
        return listing.getInstructionAfter(ins.getAddress());
    }

    boolean writes(Instruction ins, Register reg) {
        for (Object o : ins.getResultObjects())
            if (o instanceof Register && reg.equals(o)) return true;
        return false;
    }

    // The mnemonic without the "_" that the listing gives a delay-slot instruction.
    String mnemonic(Instruction ins) {
        String m = ins.getMnemonicString();
        return m.startsWith("_") ? m.substring(1) : m;
    }

    // The immediate of mov #imm,Rn, or -1.
    long immediate(Instruction ins) {
        if (!mnemonic(ins).equals("mov")) return -1;
        Scalar v = ins.getScalar(0);
        return v == null ? -1 : v.getSignedValue() & 0xFFFFFFFFL;
    }

    // The value of a register when the callee of `call` starts. A register that the delay
    // slot writes takes the slot's result, which the values at the call determine for
    // mov Rm,Rn, mov #imm,Rn, a PC-relative load, add #imm,Rn, and extu/exts of a constant.
    // Any other write leaves no value.
    Arg argumentValue(SymbolicPropogator sp, Address call, Register reg) {
        Instruction slot = delaySlot(call);
        if (slot == null || !writes(slot, reg)) return arg(sp.getRegisterValue(call, reg));
        String m = mnemonic(slot);
        Object[] first = slot.getOpObjects(0);
        Register source = first.length == 1 && first[0] instanceof Register
                ? (Register) first[0] : null;
        if (m.equals("mov") && source != null) return arg(sp.getRegisterValue(call, source));
        Long literal = literal(slot);
        if (literal != null) return new Arg(null, literal);
        if (m.equals("add") && first.length == 1 && first[0] instanceof Scalar) {
            Arg base = arg(sp.getRegisterValue(call, reg));
            if (base == null) return null;
            long sum = base.value + ((Scalar) first[0]).getSignedValue();
            return new Arg(base.rel, base.rel == null ? sum & 0xFFFFFFFFL : sum);
        }
        if (source != null && (m.startsWith("extu.") || m.startsWith("exts."))) {
            Arg v = arg(sp.getRegisterValue(call, source));
            if (v == null || v.rel != null) return null;
            int bits = m.endsWith(".b") ? 8 : 16;
            long low = v.value & ((1L << bits) - 1);
            if (m.startsWith("exts.") && (low >> (bits - 1)) != 0) low -= 1L << bits;
            return new Arg(null, low & 0xFFFFFFFFL);
        }
        return null;
    }

    // The value that mov #imm,Rn or a PC-relative mov.l or mov.w loads, or null.
    Long literal(Instruction ins) {
        String m = mnemonic(ins);
        if (m.equals("mov.l") || m.equals("mov.w")) return poolValue(ins, m.equals("mov.l") ? 4 : 2);
        long imm = immediate(ins);
        return imm == -1 ? null : imm;
    }

    // The literal of a PC-relative load, sign-extended for a word, or null.
    Long poolValue(Instruction ins, int size) {
        boolean pc = false;
        for (Object o : ins.getOpObjects(0))
            if (o instanceof Register && ((Register) o).getName().equals("pc")) pc = true;
        if (!pc) return null;
        for (Reference r : ins.getReferencesFrom()) {
            Address to = r.getToAddress();
            if (to == null || !to.isMemoryAddress()) continue;
            Long v = readWord(to, size);
            if (v == null) return null;
            if (size == 2 && (v & 0x8000L) != 0) v = (v | 0xFFFF0000L) & 0xFFFFFFFFL;
            return v;
        }
        return null;
    }

    boolean isCopyHelperCall(Instruction ins) {
        for (Reference r : ins.getReferencesFrom()) {
            if (!r.getReferenceType().isCall() || r.getToAddress() == null) continue;
            long v = r.getToAddress().getOffset() & 0xFFFFFFFFL;
            if (copyHelpers.contains(v)) return true;
        }
        return false;
    }

    boolean relativeTo(Arg v, Register base) {
        return v != null && v.rel != null && v.rel.getName().equals(base.getName());
    }

    boolean sameRelative(Arg a, Arg b) {
        return relativeTo(a, rSp) && relativeTo(b, rSp) && a.value == b.value;
    }

    // Restrict program-memory values at the context boundary. allowAccess alone does not
    // veto initialized read-only RAM in Ghidra. Symbolic stack-relative state stays available
    // for the reviewed copy helper, and a literal RAM address remains a constant address.
    static class CensusPropagator extends SymbolicPropogator {
        CensusPropagator(Program program) {
            super(program, true);
            context = memoryContext();
        }

        @Override
        protected VarnodeContext saveOffCurrentContext(Address start) {
            // flowConstants(..., saveContext=false, ...) creates fresh context stores.
            // The replacement must retain the memory policy as well as those stores.
            super.saveOffCurrentContext(start);
            return memoryContext();
        }

        private VarnodeContext memoryContext() {
            return new VarnodeContext(program, programContext, spaceContext, true) {
                @Override
                public Varnode getValue(Varnode node, boolean signed, ContextEvaluator evaluator) {
                    if (node != null && node.isAddress() && !isSymbolicSpace(node.getSpace())) {
                        long address = node.getOffset() & 0xFFFFFFFFL;
                        if (address >= ROM_HI || node.getSize() > ROM_HI - address) return null;
                    }
                    return super.getValue(node, signed, evaluator);
                }
            };
        }
    }

    SymbolicPropogator propagator(Site s) {
        Address key = s.accessor;
        if (key == null) return null;
        if (spCache.containsKey(key)) return spCache.get(key);
        SymbolicPropogator sp = null;
        try {
            AddressSetView body = s.func != null ? s.func.getBody()
                    : new AddressSet(regionOf(s.at)[0], regionOf(s.at)[1]);
            // recordStartEndState=true makes getRegisterValue return the value at the address,
            // not the final value.
            sp = new CensusPropagator(currentProgram);
            sp.flowConstants(key, body, new ContextEvaluatorAdapter(), false, monitor);
        } catch (Exception e) {
            println("  SP failed at " + key + ": " + e);
            sp = null;
        }
        spCache.put(key, sp);
        return sp;
    }

    // Bounds of a code region outside functions: walk backward and forward through
    // instructions while none belongs to a function.
    Address[] regionOf(Address at) {
        Instruction ins = listing.getInstructionContaining(at);
        if (ins == null) return new Address[]{at, at};
        Address[] hit = regionCache.get(ins.getAddress());
        if (hit != null) return hit;
        Address lo = ins.getAddress(), hi = ins.getMaxAddress();
        Instruction cur = ins;
        for (int k = 0; k < REGION_SCAN; k++) {
            Instruction p = listing.getInstructionBefore(cur.getAddress());
            if (p == null || fm.getFunctionContaining(p.getAddress()) != null) break;
            cur = p; lo = cur.getAddress();
        }
        cur = ins;
        for (int k = 0; k < REGION_SCAN; k++) {
            Instruction n = listing.getInstructionAfter(cur.getAddress());
            if (n == null || fm.getFunctionContaining(n.getAddress()) != null) break;
            cur = n; hi = cur.getMaxAddress();
        }
        Address[] out = {lo, hi};
        regionCache.put(ins.getAddress(), out);
        return out;
    }

    HighFunction highFunc(Function f) {
        Address k = f.getEntryPoint();
        if (hfCache.containsKey(k)) return hfCache.get(k);
        HighFunction hf = null;
        try {
            DecompileResults r = ifc.decompileFunction(f, 90, monitor);
            hf = r.getHighFunction();
        } catch (Exception e) { /* the fallback below will handle it */ }
        hfCache.put(k, hf);
        return hf;
    }

    PcodeOpAST findCall(HighFunction hf, Address at) {
        Iterator<PcodeOpAST> it = hf.getPcodeOps(at);
        while (it.hasNext()) {
            PcodeOpAST op = it.next();
            if (op.getOpcode() == PcodeOp.CALL || op.getOpcode() == PcodeOp.CALLIND) return op;
        }
        return null;
    }

    // Baseline: MapInventory.backtrack, 14 instructions backward to the nearest
    // PC-relative load. A register that the delay slot of the call writes takes the slot's
    // literal or constant, or no value.
    long[] backtrack(Address site) {
        long[] out = {-1, -1, -1};
        Instruction ins = listing.getInstructionContaining(site);
        if (ins == null) return out;
        Instruction slot = delaySlot(ins.getAddress());
        if (slot != null) {
            for (int i = 0; i < 3; i++) {
                if (!writes(slot, argRegs[i])) continue;
                Long v = literal(slot);
                out[i] = v == null ? -2 : v;
            }
        }
        Instruction cur = listing.getInstructionBefore(ins.getAddress());
        for (int k = 0; k < 14 && cur != null; k++) {
            for (Object o : cur.getResultObjects()) {
                if (!(o instanceof Register)) continue;
                Register rg = (Register) o;
                int idx = -1;
                for (int i = 0; i < 3; i++) if (rg.equals(argRegs[i])) idx = i;
                if (idx >= 0 && out[idx] == -1) {
                    long v = nearestLoad(cur);
                    out[idx] = (v == -1) ? -2 : v;
                }
            }
            if (out[0] != -1 && out[1] != -1 && out[2] != -1) break;
            cur = listing.getInstructionBefore(cur.getAddress());
        }
        for (int i = 0; i < 3; i++) if (out[i] == -2) out[i] = -1;
        return out;
    }

    long nearestLoad(Instruction cur) {
        long ia = cur.getAddress().getOffset() & 0xFFFFFFFFL;
        Address best = null;
        long bestDist = Long.MAX_VALUE;
        for (Reference r : cur.getReferencesFrom()) {
            Address to = r.getToAddress();
            if (to == null || !to.isMemoryAddress()) continue;
            long off = to.getOffset() & 0xFFFFFFFFL;
            long dist = off > ia ? off - ia : ia - off;
            if (dist < bestDist) { bestDist = dist; best = to; }
        }
        if (best != null && bestDist < 0x800 && (best.getOffset() & 0xFFFFFFFFL) < ROM_HI) {
            try { return mem.getInt(best) & 0xFFFFFFFFL; } catch (Exception e) { }
        }
        return -1;
    }

    boolean isRam(Varnode vn) {
        return vn != null && !vn.isConstant() && !vn.isRegister() && !vn.isUnique()
                && "ram".equals(vn.getAddress().getAddressSpace().getName());
    }

    Long readWord(Address a, int size) {
        if (a == null || (a.getOffset() & 0xFFFFFFFFL) >= ROM_HI) return null;
        try {
            switch (size) {
                case 1: return (long) (mem.getByte(a) & 0xff);
                case 2: return (long) (mem.getShort(a) & 0xffff);
                default: return mem.getInt(a) & 0xFFFFFFFFL;
            }
        } catch (Exception e) {
            return null;
        }
    }

    boolean hasIncomingFlow(Address addr) {
        if (rm == null || addr == null) return false;
        ReferenceIterator ri = rm.getReferencesTo(addr);
        while (ri.hasNext()) {
            Reference r = ri.next();
            if (r.getReferenceType().isFlow()) return true;
        }
        return false;
    }

    // Recover a register loaded from a ROM literal or immediate inside the call's own
    // basic block (after any merge). Every path reaching the call executes this definition.
    Long localBlockLiteral(Site s, Register reg) {
        if (listing == null || rm == null || s.at == null || reg == null) return null;
        long delta = 0;
        Instruction slot = delaySlot(s.at);
        if (slot != null && writes(slot, reg)) {
            Long lit = literal(slot);
            if (lit != null) return lit & 0xFFFFFFFFL;
            if (mnemonic(slot).equals("add") && slot.getOpObjects(0).length == 1
                    && slot.getOpObjects(0)[0] instanceof Scalar) {
                delta += ((Scalar) slot.getOpObjects(0)[0]).getSignedValue();
            } else {
                return null;
            }
        }
        Instruction cur = listing.getInstructionBefore(s.at);
        for (int step = 0; step < 64 && cur != null; step++) {
            if (s.func != null && !s.func.getBody().contains(cur.getAddress())) break;
            if (cur.isInDelaySlot() || cur.getFlowType().isCall()
                    || cur.getFlowType().isJump() || cur.getFlowType().isTerminal()) break;
            if (writes(cur, reg)) {
                Long lit = literal(cur);
                if (lit != null) return (lit + delta) & 0xFFFFFFFFL;
                if (mnemonic(cur).equals("add") && cur.getOpObjects(0).length == 1
                        && cur.getOpObjects(0)[0] instanceof Scalar) {
                    delta += ((Scalar) cur.getOpObjects(0)[0]).getSignedValue();
                } else {
                    return null;
                }
            }
            if (hasIncomingFlow(cur.getAddress())) break;
            cur = listing.getInstructionBefore(cur.getAddress());
        }
        return null;
    }

    boolean readsReg(Instruction ins, Register reg) {
        if (ins == null || reg == null) return false;
        long rStart = reg.getAddress().getOffset();
        long rEnd = rStart + reg.getMinimumByteSize();
        for (PcodeOp p : ins.getPcode()) {
            for (Varnode vn : p.getInputs()) {
                if (vn == null || !vn.isRegister()) continue;
                if (!vn.getAddress().getAddressSpace().equals(reg.getAddress().getAddressSpace())) continue;
                long vStart = vn.getAddress().getOffset();
                long vEnd = vStart + vn.getSize();
                if (vStart < rEnd && rStart < vEnd) return true;
            }
        }
        return false;
    }

    // Machine-code proof that every path from `entry` inside the callee either returns or
    // overwrites argRegs[argIndex] without reading it or reaching a call/computed jump live.
    boolean calleeIgnoresArg(Address entry, int argIndex) {
        if (entry == null || argIndex < 0 || argIndex >= 4 || fm == null || listing == null)
            return false;
        Register reg = argRegs[argIndex];
        if (reg == null) return false;
        boolean[] cached = calleeDeadArgCache.get(entry);
        if (cached != null) return cached[argIndex];
        Function callee = fm.getFunctionAt(entry);
        if (callee == null) return false;
        boolean[] dead = new boolean[4];
        for (int k = 0; k < 4; k++) dead[k] = proveArgDead(callee, argRegs[k]);
        calleeDeadArgCache.put(entry, dead);
        return dead[argIndex];
    }

    boolean proveArgDead(Function callee, Register reg) {
        if (callee == null || reg == null) return false;
        AddressSetView body = callee.getBody();
        Deque<Address> work = new ArrayDeque<>();
        Set<Address> visited = new HashSet<>();
        work.add(callee.getEntryPoint());
        visited.add(callee.getEntryPoint());
        while (!work.isEmpty()) {
            if (visited.size() > 512) return false;
            Address at = work.poll();
            Instruction ins = listing.getInstructionAt(at);
            if (ins == null || !body.contains(at)) return false;
            if (readsReg(ins, reg)) return false;
            Instruction slot = delaySlot(at);
            boolean isCallOrComputed = ins.getFlowType().isCall() || ins.getFlowType().isComputed();
            if (isCallOrComputed) {
                if (slot != null && readsReg(slot, reg)) return false;
                if (slot != null && writes(slot, reg)) continue;
                return false;
            }
            if (writes(ins, reg)) continue;
            if (ins.getFlowType().isTerminal()) {
                if (slot != null && readsReg(slot, reg)) return false;
                continue;
            }
            if (slot != null) {
                if (readsReg(slot, reg)) return false;
                if (writes(slot, reg)) continue;
            }
            for (Address target : ins.getFlows()) {
                if (target == null || !body.contains(target)) return false;
                if (visited.add(target)) work.add(target);
            }
            Address fall = ins.getFallThrough();
            if (fall != null) {
                if (!body.contains(fall)) return false;
                if (visited.add(fall)) work.add(fall);
            }
        }
        return true;
    }

    // Precedence: selector (operand is a set) > conflict (bases differ) >
    // bt_only (regression) > df_only > agree. A single backtrack value cannot be compared
    // with a set, so branching supersedes other verdicts instead of combining with them.
    // Registers proven dead on entry to the callee are outside the call ABI and excluded.
    String verdict(Site s) {
        if (!s.alts.isEmpty()) return "selector";
        boolean conflict = false, btOnly = false, dfOnly = false, any = false;
        for (int k = 0; k < 3; k++) {
            if (calleeIgnoresArg(s.wrapper, k)) continue;
            long b = s.bt[k], d = s.df[k];
            if (b == -1 && d == -1) continue;
            any = true;
            if (b != -1 && d != -1) { if (b != d) conflict = true; }
            else if (b != -1) btOnly = true;
            else dfOnly = true;
        }
        if (conflict) return "conflict";
        if (btOnly) return "bt_only";
        if (dfOnly) return "df_only";
        return any ? "agree" : "none";
    }

    void write(File f, List<Site> sites, long kernel) throws Exception {
        PrintWriter w = new PrintWriter(new FileWriter(f));
        w.println("kernel,wrapper,slot,accessor,callsite,func,bt_r4,bt_r5,bt_r6,"
                + "df_r4,df_r5,df_r6,df_r7,k4,k5,k6,k7,verdict,branch");
        String khex = String.format("%08x", kernel);
        for (Site s : sites) {
            String vd = verdict(s);
            List<long[]> rows = new ArrayList<>();
            rows.add(s.df);
            rows.addAll(s.alts);
            for (int i = 0; i < rows.size(); i++) {
                long[] d = rows.get(i);
                String[] kinds = i == 0 ? s.kind : s.altKinds.get(i - 1);
                w.println(String.format(
                        "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s",
                        khex, s.wrapper, s.slot == null ? "" : s.slot, s.accessor, s.at, s.fsrc,
                        hx(s.bt[0]), hx(s.bt[1]), hx(s.bt[2]),
                        hx(d[0]), hx(d[1]), hx(d[2]), hx(d[3]),
                        kinds[0], kinds[1], kinds[2], kinds[3], vd,
                        s.alts.isEmpty() ? "" : String.valueOf(i)));
            }
        }
        w.close();
    }

    void summary(List<Site> sites, Map<Function, Address> wrappers) {
        int n = sites.size(), btR4 = 0, dfR4 = 0, dfAll = 0, btAll = 0;
        Map<String, Integer> vd = new TreeMap<>(), kd = new TreeMap<>(), fs = new TreeMap<>();
        for (Site s : sites) {
            if (s.bt[0] != -1) btR4++;
            if (s.df[0] != -1) dfR4++;
            for (int k = 0; k < 3; k++) { if (s.bt[k] != -1) btAll++; if (s.df[k] != -1) dfAll++; }
            vd.merge(verdict(s), 1, Integer::sum);
            kd.merge(s.kind[0], 1, Integer::sum);
            fs.merge(s.fsrc, 1, Integer::sum);
        }
        int selSites = 0, selRows = 0;
        for (Site s : sites) if (!s.alts.isEmpty()) { selSites++; selRows += s.alts.size() + 1; }
        println("VQ_RES sites=" + n + " bt_r4=" + btR4 + " df_r4=" + dfR4
                + " resolution bt=" + pct(btR4, n) + "% df=" + pct(dfR4, n) + "%");
        println("VQ_RES operand branching: " + selSites + " sites -> " + selRows + " rows");
        println("VQ_RES r4/r5/r6 operands: bt=" + btAll + " df=" + dfAll + " of " + (n * 3));
        println("VQ_RES verdict: " + vd);
        println("VQ_RES df_r4 source: " + kd);
        println("VQ_RES site function: " + fs);
        // Wrappers with no call references to their entries.
        for (Map.Entry<Function, Address> e : wrappers.entrySet()) {
            boolean any = false;
            for (Site s : sites) if (s.wrapper.equals(e.getKey().getEntryPoint())) { any = true; break; }
            if (!any) println("VQ_RES wrapper without call sites: " + e.getKey().getEntryPoint());
        }
    }

    int pct(int a, int b) { return b == 0 ? 0 : (a * 100) / b; }

    String hx(long v) { return v == -1 ? "" : String.format("%08x", v); }
}
