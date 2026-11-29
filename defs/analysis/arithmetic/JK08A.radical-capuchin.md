# JK08A bounded threshold comparison

The explicit `00060FB4` window `0006160C..00061630` reads the byte coordinate
at `FFFF2773` and passes it to natural `00026474` with table `00012362` and
axis `00012FDE`. Its eight semantic bytes retain the physical neighbor at
`0001236A`. The stock axis has repeated knots; the independent equation keeps
the natural reverse search, equality and endpoint behavior.

The selected uint8 threshold remains in R14. Call `00061626` receives the
independent uint16 timer at `FFFF8C90` in R1 and constant 10 in R0 after delay
slot `00061628`. The table is neither divider operand. Comparison `0006162A`
tests `threshold >= floor(timer / 10)`, and `0006162C` converts it to Boolean.
Store `0006162E` publishes the full 32-bit Boolean at `FFFF8CB4`, whose native
owner is `raw_state_div10_threshold_result_longword/ram`.

The exact comparison-output proposal replaces only the original attributed
physical reader on `00021BBC` and its ledger selector. It retains the parent
reader and every other property. Independent variation of only the table
must change threshold and Boolean while holding the full input context,
RAM, axis, neighbor, divider operands and quotient fixed. The common original
also contains comparison equality, both Boolean results, timer boundaries,
complete raw state, physical sources and actual terminal streams.

The fixture aliases the native RAM pointer at `00061730` into simulator RAM.
The separately assembled observing return starts at `00061630`, outside the
tested stock instructions, and restores the continuation from SP+24. These
premises establish neither complete parent reachability nor later state
processing, physical units, scale, scheduling or hardware behavior.
