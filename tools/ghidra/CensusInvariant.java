// Synthetic operand-provenance checks for ResolveAccessors.
// Run through tools/tests/test_resolve_accessors.py; no stock image or L0 is changed.
//@category VQ.Tests
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.DecompInterface;
import ghidra.program.model.address.Address;
import ghidra.program.model.lang.Register;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Program;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.pcode.PcodeBlockBasic;
import ghidra.program.model.pcode.HighFunction;
import ghidra.program.model.pcode.HighFunctionDBUtil;
import ghidra.program.model.pcode.PcodeOp;
import ghidra.program.model.pcode.PcodeOpAST;
import ghidra.program.model.pcode.Varnode;
import ghidra.program.model.pcode.VarnodeAST;
import ghidra.program.util.ContextEvaluatorAdapter;
import ghidra.program.util.SymbolicPropogator;
import ghidra.util.task.TaskMonitor;
import java.io.File;
import java.nio.file.Files;
import java.util.List;

public class CensusInvariant extends GhidraScript {
    int unique = 1;
    List<PcodeBlockBasic> blocks;
    int blockNumber;

    void require(boolean condition, String message) {
        if (!condition) throw new IllegalStateException(message);
    }

    Varnode constant(long value) {
        return new Varnode(currentProgram.getAddressFactory().getConstantSpace().getAddress(value), 4);
    }

    Varnode unknown() {
        return new Varnode(currentProgram.getRegister("r5").getAddress(), 4);
    }

    PcodeBlockBasic block() {
        return blocks.get(blockNumber++ % blocks.size());
    }

    void blocks() throws Exception {
        words(0x380, 0x2448, 0x8902, 0xe001, 0x000b, 0x0009, 0xe002, 0x000b, 0x0009);
        disassemble(toAddr(0x380));
        Function function = createFunction(toAddr(0x380), null);
        DecompInterface decompiler = new DecompInterface();
        try {
            decompiler.openProgram(currentProgram);
            blocks = decompiler.decompileFunction(function, 30, monitor).getHighFunction().getBasicBlocks();
            require(blocks.size() >= 2, "synthetic selector has no incoming blocks");
        } finally {
            decompiler.dispose();
        }
    }

    Varnode operation(PcodeBlockBasic block, int opcode, int size, Varnode... inputs) {
        VarnodeAST output = new VarnodeAST(
                currentProgram.getAddressFactory().getUniqueSpace().getAddress(unique * 16), size, unique);
        PcodeOpAST op = new PcodeOpAST(toAddr(0x100), unique++, opcode, inputs.length);
        op.setParent(block);
        for (int i = 0; i < inputs.length; i++) op.setInput(inputs[i], i);
        op.setOutput(output);
        output.setDef(op);
        return output;
    }

    static class FallbackProbe extends ResolveAccessors {
        String selected;
        long value = 0xc3ff;
        boolean copy;

        FallbackProbe() {}

        void program(Program program, TaskMonitor taskMonitor) {
            currentProgram = program;
            monitor = taskMonitor;
            listing = program.getListing();
            mem = program.getMemory();
            fm = program.getFunctionManager();
            ifc = new DecompInterface();
            ifc.openProgram(program);
            for (int i = 0; i < 4; i++) argRegs[i] = program.getRegister("r" + (i + 4));
        }

        FallbackProbe(String selected, long value, boolean copy) {
            this.selected = selected;
            this.value = value;
            this.copy = copy;
        }

        Long valueFor(Register register) {
            return selected == null || selected.equals(register.getName()) ? value : null;
        }

        @Override
        Long copiedRomSource(Site site, Register register) {
            return copy ? valueFor(register) : null;
        }

        @Override
        Long propagated(Site site, Register register) {
            return copy ? null : valueFor(register);
        }

    }

    ResolveAccessors.Site selector(Varnode... arguments) {
        return selector(new FallbackProbe(), arguments);
    }

    ResolveAccessors.Site selector(FallbackProbe resolver, Varnode... arguments) {
        ResolveAccessors.Site site = new ResolveAccessors.Site();
        for (int i = 0; i < 4; i++)
            resolver.argRegs[i] = currentProgram.getRegister("r" + (i + 4));
        Varnode[] inputs = new Varnode[arguments.length + 1];
        inputs[0] = constant(0x200);
        for (int i = 0; i < arguments.length; i++) {
            inputs[i + 1] = arguments[i];
            Long value = resolver.argValue(arguments[i]);
            site.df[i] = value == null ? -1 : value;
            site.kind[i] = value == null ? "dyn" : resolver.kindOf(arguments[i]);
        }
        resolver.selectorBranches(site, inputs);
        resolver.dataflow(site);
        return site;
    }

    void selectors(File directory) throws Exception {
        PcodeBlockBasic block = block();
        Varnode bases = operation(block, PcodeOp.MULTIEQUAL, 4, constant(0x15022), constant(0x15042));
        Varnode values = operation(block, PcodeOp.MULTIEQUAL, 4, constant(0xc3ff), unknown());
        ResolveAccessors.Site site = selector(bases, values, constant(7), unknown());
        require(site.df[1] == 0xc3ff && site.alts.get(0)[1] == -1, "value crosses a selector edge");
        require(site.kind[1].equals("phi") && site.altKinds.get(0)[1].equals("dyn"),
                "selector provenance crosses an edge");
        require(site.df[2] == 7 && site.alts.get(0)[2] == 7, "shared constant is lost");

        values = operation(block, PcodeOp.MULTIEQUAL, 4, unknown(), constant(0xc3ff));
        site = selector(bases, values, constant(7), unknown());
        require(site.df[1] == -1 && site.alts.get(0)[1] == 0xc3ff, "known alternate is lost");
        require(site.kind[1].equals("dyn") && site.altKinds.get(0)[1].equals("phi"),
                "alternate provenance is lost");
        site.wrapper = toAddr(0x200);
        site.accessor = toAddr(0x100);
        site.at = toAddr(0x110);
        new ResolveAccessors().write(new File(directory, "selector.csv"), List.of(site), 0x200);

        Varnode unrelated = operation(block(), PcodeOp.MULTIEQUAL, 4,
                constant(3), constant(4));
        site = selector(bases, unrelated, constant(7), unknown());
        require(site.df[1] == -1 && site.alts.get(0)[1] == -1, "unrelated phi edges are aligned");

        Varnode same = operation(block, PcodeOp.MULTIEQUAL, 4, constant(3), constant(3));
        site = selector(same);
        require(site.alts.isEmpty() && site.df[1] == -1, "collapsed selector uses a fallback");

        Varnode sameOtherBlock = operation(blocks.get(1), PcodeOp.MULTIEQUAL, 4,
                constant(0x136c4), constant(0x136c4));
        site = selector(bases, sameOtherBlock, constant(7), unknown());
        require(site.df[0] == 0x15022 && site.alts.get(0)[0] == 0x15042,
                "selector bases lost beside constant-folded phi");
        require(site.df[1] == 0x136c4 && site.alts.get(0)[1] == 0x136c4,
                "constant-folded phi in another block is overwritten by selector");
        require(site.kind[1].equals("slice") && site.altKinds.get(0)[1].equals("slice"),
                "constant-folded phi provenance is lost");

        Varnode fourth = operation(block, PcodeOp.MULTIEQUAL, 4, constant(9), unknown());
        site = selector(constant(0x15022), constant(7), constant(8), fourth);
        require(site.df[3] == 9 && site.alts.get(0)[3] == -1, "r7 does not follow its edge");

        Varnode shorts = operation(block, PcodeOp.MULTIEQUAL, 2, constant(0xffff), constant(0x7fff));
        Varnode extended = operation(block, PcodeOp.INT_SEXT, 4, shorts);
        site = selector(bases, extended, constant(7), unknown());
        require(site.df[1] == 0xffffffffL && site.alts.get(0)[1] == 0x7fff,
                "transfer after the selector is ignored");

        PcodeBlockBasic inner = block();
        Varnode setBases = operation(inner, PcodeOp.MULTIEQUAL, 4,
                constant(0xa09a), constant(0xa0da));
        Varnode clearBases = operation(inner, PcodeOp.MULTIEQUAL, 4,
                constant(0xa01a), constant(0xa05a));
        Varnode nestedBases = operation(block, PcodeOp.MULTIEQUAL, 4, setBases, clearBases);
        Varnode nestedY = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(0x13046), constant(0x1304e));
        site = selector(nestedBases, constant(0x13026), nestedY);
        require(site.alts.size() == 3, "nested selector paths are missing");
        long[][] expected = {{0xa09a, 0x13046}, {0xa0da, 0x13046},
                {0xa01a, 0x1304e}, {0xa05a, 0x1304e}};
        for (int i = 0; i < expected.length; i++) {
            long[] row = i == 0 ? site.df : site.alts.get(i - 1);
            require(row[0] == expected[i][0] && row[1] == 0x13026 && row[2] == expected[i][1],
                    "nested selector pairs values from different paths");
        }
        site.wrapper = toAddr(0x200);
        site.accessor = toAddr(0x100);
        site.at = toAddr(0x110);
        new ResolveAccessors().write(new File(directory, "nested.csv"), List.of(site), 0x200);

        Varnode setAxis = operation(inner, PcodeOp.MULTIEQUAL, 4, constant(3), unknown());
        Varnode clearAxis = operation(inner, PcodeOp.MULTIEQUAL, 4, unknown(), constant(4));
        Varnode nestedAxis = operation(block, PcodeOp.MULTIEQUAL, 4, setAxis, clearAxis);
        site = selector(nestedBases, nestedAxis, nestedY);
        require(site.df[1] == 3 && site.alts.get(0)[1] == -1
                && site.alts.get(1)[1] == -1 && site.alts.get(2)[1] == 4,
                "nested unknown operands borrow another path's value");

        site = selector(nestedBases, setAxis, nestedY);
        require(site.df[1] == -1 && site.alts.stream().allMatch(row -> row[1] == -1),
                "an unrelated outer merge joins a nested selector");

        Varnode incompatible = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(1), constant(2), constant(3));
        site = selector(nestedBases, incompatible, nestedY);
        require(site.df[1] == -1 && site.alts.stream().allMatch(row -> row[1] == -1),
                "merges with different edge counts are aligned");

        Varnode cycle = operation(block, PcodeOp.MULTIEQUAL, 4, constant(7), unknown());
        ((PcodeOpAST) cycle.getDef()).setInput(cycle, 1);
        site = selector(constant(0x15022), cycle, constant(8));
        require(site.df[1] == 7 && site.alts.size() == 1 && site.alts.get(0)[1] == -1,
                "a cyclic selector is not bounded by the slice");

        Varnode upper = operation(block, PcodeOp.MULTIEQUAL, 2, unknown(), constant(0xffff));
        Varnode packed = operation(block, PcodeOp.PIECE, 4, upper,
                new Varnode(currentProgram.getAddressFactory().getConstantSpace().getAddress(0xb400), 2));
        Varnode low = operation(block, PcodeOp.SUBPIECE, 2, packed, constant(0));
        Varnode lowExtended = operation(block, PcodeOp.INT_ZEXT, 4, low);
        site = selector(new FallbackProbe("r6", 0xb400, false),
                constant(0x17196), constant(0x14912), lowExtended);
        require(site.df[2] == 0xb400 && !site.branching && site.kind[2].equals("sp"),
                "a discarded upper-half merge blocks the low-word fallback");
        Varnode high = operation(block, PcodeOp.SUBPIECE, 2, packed, constant(2));
        site = selector(new FallbackProbe("r6", 0xb400, false),
                constant(0x17196), constant(0x14912), high);
        require(site.df[2] == -1 && site.branching,
                "a selected upper-half merge borrows a path-global fallback");

        Varnode literalWord = new Varnode(
                currentProgram.getAddressFactory().getConstantSpace().getAddress(0xb400), 2);
        Varnode signedWord = operation(block, PcodeOp.INT_SEXT, 4, literalWord);
        require(new ResolveAccessors().argValue(signedWord) == 0xffffb400L,
                "a constant sign extension ignores the input width");
        Varnode lowWord = operation(block, PcodeOp.SUBPIECE, 2, signedWord, constant(0));
        Varnode unsignedWord = operation(block, PcodeOp.INT_ZEXT, 4, lowWord);
        require(new ResolveAccessors().argValue(unsignedWord) == 0xb400L,
                "a constant subregister extension retains the sign bits");
        Varnode highWord = operation(block, PcodeOp.SUBPIECE, 2, signedWord, constant(2));
        require(new ResolveAccessors().argValue(highWord) == 0xffffL,
                "a constant subregister ignores its byte offset");

        Varnode coordinates = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(0xffffb400L), constant(0), unknown());
        Varnode coordinateWord = operation(block, PcodeOp.SUBPIECE, 2, coordinates, constant(0));
        Varnode coordinate = operation(block, PcodeOp.INT_ZEXT, 4, coordinateWord);
        site = selector(new FallbackProbe("r6", 0xb400, false),
                constant(0x17196), constant(0x14912), coordinate);
        require(site.df[2] == 0xb400 && site.alts.get(0)[2] == 0 && site.alts.get(1)[2] == -1,
                "a low-word extension replaces the other coordinate paths");

        Varnode sharedAxis = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(0x15d60), constant(0x15d60));
        Varnode shiftedAxis = operation(block, PcodeOp.INT_ADD, 4, sharedAxis, constant(16));
        site = selector(constant(0x14cba), shiftedAxis, constant(7));
        require(site.df[1] == 0x15d70 && site.alts.isEmpty(),
                "arithmetic discards a merge whose incoming values agree");

        Varnode sharedBase = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(0xa20a), constant(0xa20a));
        Varnode sharedX = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(0x135c8), constant(0x135c8));
        Varnode sharedY = operation(block, PcodeOp.MULTIEQUAL, 4,
                constant(0x135b8), constant(0x135b8));
        site = selector(sharedBase, sharedX, sharedY, unknown());
        require(site.df[0] == 0xa20a && site.df[1] == 0x135c8 && site.df[2] == 0x135b8,
                "equal incoming bases or axes disappear beside a runtime coordinate");

        Varnode clamped = operation(inner, PcodeOp.MULTIEQUAL, 4, constant(0xffff), unknown());
        Varnode highCoordinate = operation(block, PcodeOp.INT_SUB, 4, clamped, constant(0x3c00));
        Varnode lowCoordinate = operation(block, PcodeOp.INT_LEFT, 4, clamped, constant(2));
        Varnode selectedCoordinate = operation(block, PcodeOp.MULTIEQUAL, 4,
                lowCoordinate, highCoordinate);
        Varnode selectedWord = operation(block, PcodeOp.SUBPIECE, 2, selectedCoordinate, constant(0));
        site = selector(operation(block, PcodeOp.MULTIEQUAL, 4, constant(0x15042), constant(0x15022)),
                operation(block, PcodeOp.INT_ZEXT, 4, selectedWord));
        require(site.df[1] == -1 && site.alts.get(0)[1] == -1,
                "a clamp's maximum replaces the varying high or low coordinate");

        Varnode index = operation(block, PcodeOp.MULTIEQUAL, 4, constant(15), constant(0));
        Varnode scaled = operation(block, PcodeOp.INT_MULT, 4, index, constant(32));
        Varnode axis = operation(block, PcodeOp.INT_ADD, 4, constant(0xfa7c), scaled);
        for (int argument = 0; argument < 4; argument++) {
            Varnode[] arguments = {constant(0x15022), constant(7), constant(8), constant(9)};
            arguments[argument] = axis;
            site = selector(arguments);
            require(site.branching && site.alts.isEmpty() && site.df[argument] == -1
                    && site.kind[argument].equals("dyn"), "arithmetic hides a merged operand");
            for (int other = 0; other < 4; other++)
                if (other != argument) require(site.df[other] == arguments[other].getOffset(),
                        "a shared constant is lost beside a merged arithmetic operand");
        }
        axis = operation(block, PcodeOp.INT_ADD, 4, scaled, constant(0xfa7c));
        site = selector(constant(0x15022), axis, constant(7), unknown());
        require(site.df[1] == -1 && site.branching, "right-hand base hides a merge");

        Varnode deep = axis;
        for (int i = 0; i <= ResolveAccessors.SLICE_DEPTH; i++)
            deep = operation(block, PcodeOp.COPY, 4, deep);
        site = selector(constant(0x15022), deep, constant(7), unknown());
        require(site.df[1] == -1 && site.branching, "slice depth hides a merge");

        Varnode load = operation(block, PcodeOp.LOAD, 4, constant(0), axis);
        site = selector(constant(0x15022), load, constant(7), unknown());
        require(site.df[1] == -1 && site.branching, "a load address hides a merge");

        Varnode fixed = operation(block, PcodeOp.INT_ADD, 4, constant(0xfa7c), constant(480));
        site = selector(constant(0x15022), fixed, constant(7), constant(8));
        require(!site.branching && site.df[1] == 0xfc5c,
                "ordinary constant arithmetic is treated as a merged operand");

        Varnode centered = operation(block, PcodeOp.INT_ADD, 4,
                operation(block, PcodeOp.INT_SEXT, 4, shorts), constant(0x8000));
        site = selector(new FallbackProbe("r5", 0x15d60, false),
                constant(0x14c9a), unknown(), centered);
        require(site.df[1] == 0x15d60 && site.kind[1].equals("shared_sp")
                && site.df[2] == -1, "a merged coordinate discards the shared fallback axis");

        for (boolean copy : new boolean[]{false, true}) {
            site = selector(new FallbackProbe("r5", 0x15d60, copy), bases, unknown(), constant(7));
            String kind = copy ? "shared_copy" : "shared_sp";
            require(site.df[1] == 0x15d60 && site.alts.get(0)[1] == 0x15d60,
                    "an unmerged fallback is absent from a selector tuple");
            require(site.kind[1].equals(kind) && site.altKinds.get(0)[1].equals(kind),
                    "a shared fallback loses its provenance");
            site.wrapper = toAddr(0x200);
            site.accessor = toAddr(0x100);
            site.at = toAddr(0x110);
            new ResolveAccessors().write(new File(directory, kind + ".csv"), List.of(site), 0x200);

            site = selector(new FallbackProbe("r5", 0x15d60, copy), bases);
            require(site.df[1] == -1 && site.alts.get(0)[1] == -1,
                    "an absent call input borrows a shared fallback");
        }

        // Purely dynamic deep merge alongside a constant-carrying selector must not expand
        // exponentially and must still block path-global fallback on the dynamic argument.
        Varnode dynamicDiamond = unknown();
        for (int i = 0; i < ResolveAccessors.SLICE_DEPTH; i++)
            dynamicDiamond = operation(inner, PcodeOp.MULTIEQUAL, 4, dynamicDiamond, dynamicDiamond);
        site = selector(new FallbackProbe("r6", 0xb400, false),
                bases, constant(0x13026), dynamicDiamond);
        require(site.branching && site.alts.size() == 1
                && site.df[0] == 0x15022 && site.alts.get(0)[0] == 0x15042
                && site.df[2] == -1 && site.alts.get(0)[2] == -1,
                "a purely dynamic deep merge breaks selector expansion or borrows fallback");
    }

    void words(long at, int... words) throws Exception {
        byte[] bytes = new byte[words.length * 2];
        for (int i = 0; i < words.length; i++) {
            bytes[i * 2] = (byte) (words[i] >> 8);
            bytes[i * 2 + 1] = (byte) words[i];
        }
        currentProgram.getMemory().setBytes(toAddr(at), bytes);
    }

    ResolveAccessors.Site omittedAxis(FallbackProbe resolver, long entry, long callee,
            boolean overwrite, boolean existingOverride)
            throws Exception {
        words(entry, 0xd50f, 0x2008, 0x8905, 0xd10f, 0x410b, 0x0009,
                0xd40e, 0xa003, 0x0009, 0xd40e, 0xd50e, overwrite ? 0x6563 : 0x0009,
                0xd10e, 0x410b, 0x0009, 0x000b, 0x0009);
        words(entry + 0x40, 0x0001, 0x6de6, 0x0000, 0x0660, 0x0001, 0x6fa6,
                0x0001, 0x6fe6, 0x0001, 0x6e26, 0x0000, (int) callee);
        disassemble(toAddr(entry));
        Function caller = createFunction(toAddr(entry), null);
        if (existingOverride) {
            int transaction = currentProgram.startTransaction("synthetic-call-override");
            try {
                HighFunctionDBUtil.writeOverride(caller, toAddr(entry + 0x1a),
                        resolver.calleePrototype(toAddr(0x680)).signature);
            } finally {
                currentProgram.endTransaction(transaction, true);
            }
            resolver.ifc.flushCache();
        }
        HighFunction high = resolver.highFunc(caller);
        require(high != null, "synthetic caller does not decompile");
        PcodeOpAST call = resolver.findCall(high, toAddr(entry + 0x1a));
        require(call != null && call.getNumInputs() >= 2, "synthetic caller has no base input");
        ResolveAccessors.Site site = new ResolveAccessors.Site();
        site.at = toAddr(entry + 0x1a);
        site.wrapper = toAddr(callee);
        site.accessor = toAddr(entry);
        site.func = caller;
        // Reproduce an incomplete cached caller model. The independent callee body
        // must supply the ABI and a fresh caller model must recover the real input phi.
        while (call.getNumInputs() > 2) call.removeInput(call.getNumInputs() - 1);
        ResolveAccessors.Site incomplete = new ResolveAccessors.Site();
        incomplete.at = site.at;
        incomplete.wrapper = site.wrapper;
        incomplete.func = caller;
        resolver.dataflow(incomplete);
        require(incomplete.df[1] == -1 && incomplete.alts.get(0)[1] == -1,
                "the omitted-input control does not reproduce the loss");
        boolean refined = resolver.refineCallInputs(site, call);
        require(refined == (callee != 0x680 && !existingOverride),
                "call input refinement ignores the callee ABI or existing override");
        resolver.dataflow(site);
        require(site.input[1] == (callee != 0x680 && !existingOverride),
                "the caller cache retains an omitted or overridden input");
        return site;
    }

    void missingInputs(File directory) throws Exception {
        words(0x600, 0x6043, 0x305c, 0x306c, 0x000b, 0x0009);
        words(0x660, 0x6502, 0x000b, 0x0009);
        words(0x680, 0x6043, 0x000b, 0x0009);
        words(0x6a0, 0x6043, 0x305c, 0x000b, 0x0009);
        for (long entry : new long[]{0x600, 0x660, 0x680, 0x6a0}) {
            disassemble(toAddr(entry));
            require(createFunction(toAddr(entry), null) != null, "synthetic callee is missing");
        }
        FallbackProbe resolver = new FallbackProbe("r5", 0x16e26, false);
        resolver.program(currentProgram, monitor);
        try {
            ResolveAccessors.Site site = omittedAxis(resolver, 0x500, 0x600, false, false);
            require(site.alts.size() == 1, "omitted-input selector paths are missing");
            for (long[] row : List.of(site.df, site.alts.get(0))) {
                long expected = row[0] == 0x16fe6 ? 0x16e26 : -1;
                require(row[1] == expected, "an omitted axis is lost or crosses a native path");
            }
            new ResolveAccessors().write(new File(directory, "omitted-axis.csv"), List.of(site), 0x600);

            site = omittedAxis(resolver, 0x700, 0x680, false, false);
            require(site.df[1] == -1 && site.alts.get(0)[1] == -1,
                    "a register that the callee does not take becomes an argument");
            site = omittedAxis(resolver, 0x900, 0x600, true, false);
            require(site.df[1] == -1 && site.alts.get(0)[1] == -1,
                    "a native overwrite exposes an earlier axis literal");
            site = omittedAxis(resolver, 0xb00, 0x600, false, true);
            require(site.df[1] == -1 && site.alts.get(0)[1] == -1,
                    "a preexisting call override is replaced");
            site = omittedAxis(resolver, 0xd00, 0x6a0, false, false);
            require(!site.input[2] && site.df[2] == -1 && site.alts.get(0)[2] == -1,
                    "a two-input callee receives a residual r6 value");

            // Dead-argument proof: callee 0x6a0 ignores r6 while 0x600 reads it.
            require(resolver.calleeIgnoresArg(toAddr(0x6a0), 2),
                    "a two-input callee that never reads r6 must be proved dead");
            require(!resolver.calleeIgnoresArg(toAddr(0x600), 2),
                    "a three-input callee reading r6 must not be proved dead");
            ResolveAccessors.Site deadProbe = new ResolveAccessors.Site();
            deadProbe.wrapper = toAddr(0x6a0);
            deadProbe.df[0] = 0x1000;
            deadProbe.df[1] = 0x2000;
            deadProbe.bt[0] = 0x1000;
            deadProbe.bt[1] = 0x2000;
            deadProbe.bt[2] = 0x9999;
            require("agree".equals(resolver.verdict(deadProbe)),
                    "dead r6 backtrack produced " + resolver.verdict(deadProbe) + " instead of agree");
            deadProbe.wrapper = toAddr(0x600);
            require("bt_only".equals(resolver.verdict(deadProbe)),
                    "live r6 backtrack produced " + resolver.verdict(deadProbe) + " instead of bt_only");

            // Correlated CBRANCH predicate pruning and post-merge local literal recovery.
            words(0x0e00,
                    0x6843, 0x6083, 0xc801, 0x890a, 0xd50e, 0x6083, 0xc802, 0x8902,
                    0xd40d, 0xa00f, 0x0009, 0xd40d, 0xa00c, 0x0009, 0x0009, 0xd50c,
                    0x6083, 0xc801, 0x8902, 0xd40b, 0xa004, 0x0009, 0xd40a, 0xa001,
                    0x0009, 0x0009, 0xd609, 0xd10a, 0x410b, 0x0009, 0x000b, 0x0009);
            words(0x0e44,
                    0x0001, 0x304e, 0x0000, 0xa01a, 0x0000, 0xa05a, 0x0001, 0x3046,
                    0x0000, 0xdead, 0x0000, 0xa09a, 0x0001, 0x1aaf, 0x0000, 0x0600);
            disassemble(toAddr(0x0e00));
            Function corrCaller = createFunction(toAddr(0x0e00), null);
            require(corrCaller != null, "synthetic correlated caller is missing");
            ResolveAccessors.Site corrSite = new ResolveAccessors.Site();
            corrSite.at = toAddr(0x0e38);
            corrSite.wrapper = toAddr(0x0600);
            corrSite.accessor = toAddr(0x0e00);
            corrSite.func = corrCaller;
            PcodeOpAST corrCall = resolver.findCall(resolver.highFunc(corrCaller), corrSite.at);
            require(corrCall != null, "synthetic correlated call is missing");
            resolver.refineCallInputs(corrSite, corrCall);
            resolver.dataflow(corrSite);
            require(corrSite.alts.size() == 2,
                    "correlated branches emitted " + (corrSite.alts.size() + 1) + " rows instead of 3");
            java.util.Set<String> pairs = new java.util.HashSet<>();
            pairs.add(String.format("%x:%x:%x", corrSite.df[0], corrSite.df[1], corrSite.df[2]));
            for (long[] alt : corrSite.alts)
                pairs.add(String.format("%x:%x:%x", alt[0], alt[1], alt[2]));
            require(pairs.equals(java.util.Set.of("a01a:1304e:11aaf", "a05a:1304e:11aaf", "a09a:13046:11aaf")),
                    "correlated branches or post-merge literal mismatch: " + pairs);
        } finally {
            resolver.ifc.dispose();
        }
    }

    SymbolicPropogator.Value value(long entry, long at, boolean restricted) throws Exception {
        disassemble(toAddr(entry));
        Function function = createFunction(toAddr(entry), null);
        require(function != null, "synthetic function is missing");
        SymbolicPropogator propagator = restricted
                ? new ResolveAccessors.CensusPropagator(currentProgram)
                : new SymbolicPropogator(currentProgram, true);
        propagator.flowConstants(toAddr(entry), function.getBody(), new ContextEvaluatorAdapter(), false, monitor);
        return propagator.getRegisterValue(toAddr(at), currentProgram.getRegister("r6"));
    }

    void memory() throws Exception {
        MemoryBlock rom = currentProgram.getMemory().createInitializedBlock(
                "census_rom", toAddr(0x100), 0x1000, (byte) 0, monitor, false);
        rom.setExecute(true);
        MemoryBlock ram = currentProgram.getMemory().createInitializedBlock(
                "census_ram", toAddr(0xffff31b6L), 2, (byte) 0xff, monitor, false);
        ram.setWrite(false);
        words(0x100, 0xd103, 0x6611, 0x666d, 0x0009, 0x000b, 0x0009);
        words(0x110, 0xffff, 0x31b6);
        words(0x140, 0xd103, 0x6611, 0x666d, 0x0009, 0x000b, 0x0009);
        words(0x150, 0xffff, 0x31b6);
        SymbolicPropogator.Value baseline = value(0x100, 0x106, false);
        require(baseline != null && !baseline.isRegisterRelativeValue() && baseline.getValue() == 0xffff,
                "read-only RAM control does not reproduce the original failure");
        SymbolicPropogator.Value rejected = value(0x140, 0x146, true);
        require(rejected == null || rejected.isRegisterRelativeValue(), "RAM content becomes a constant");

        words(0x180, 0xd103, 0x6611, 0x666d, 0x0009, 0x000b, 0x0009);
        words(0x190, 0, 0x0300);
        words(0x300, 0xbeef);
        SymbolicPropogator.Value literal = value(0x180, 0x186, true);
        require(literal != null && !literal.isRegisterRelativeValue() && literal.getValue() == 0xbeef,
                "ROM contents are lost");

        words(0x1c0, 0xd603, 0x0009, 0x000b, 0x0009);
        words(0x1d0, 0xffff, 0x31b6);
        literal = value(0x1c0, 0x1c2, true);
        require(literal != null && !literal.isRegisterRelativeValue()
                && (literal.getValue() & 0xffffffffL) == 0xffff31b6L,
                "a literal RAM address is confused with RAM content: "
                + (literal == null ? "null" : literal.getValue() + "/" + literal.isRegisterRelativeValue()));

        words(0x200, 0x66f3, 0x7608, 0x000b, 0x0009);
        SymbolicPropogator.Value stack = value(0x200, 0x204, true);
        require(stack != null && stack.isRegisterRelativeValue() && stack.getValue() == 8
                && stack.getRelativeRegister().getName().equals("r15"), "symbolic stack state is lost");
    }

    public void run() throws Exception {
        File directory = new File(getScriptArgs()[0]);
        directory.mkdirs();
        memory();
        blocks();
        selectors(directory);
        missingInputs(directory);
        Files.writeString(new File(directory, "result.json").toPath(), "{\"result\":\"pass\"}\n");
        println("CENSUS_INVARIANT: PASS");
    }
}
