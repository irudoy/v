// Reusable read-only firmware and map-analysis queries over the native kb graph.
//
// Run each query independently. Parameter $rom selects a characterized ROM in
// `:Kb:CensusMap` / `:Kb:CensusAxis` (every exact-code sibling of `7mfk`:
// JK08A, JK00A, JK03A, JK03B; and the canonical L0 image of every other layout
// per `kb.census_graph.target_roms`); call-graph queries take $layout (e.g.
// "7mfk"). For non-`7mfk` exact-code siblings, query via the layout's canonical
// image. The graph is a reproducible projection; query output is not a durable
// claim.
//
// mgconsole:  :param rom "JK08A";  :param layout "7mfk";
// driver:     session.run(query, rom="JK08A")
// mcp-memgraph has no parameter binding; substitute the reviewed ROM or layout.


// Map inventory by current confidence and role.
MATCH (m:Kb:CensusMap {rom:$rom})
OPTIONAL MATCH (mean:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout:m.layout, kind:'tbl', address:m.address})
WITH m, coalesce(s.level, mean.level, 'candidate') AS confidence,
     coalesce(s.role, mean.role, 'table') AS role
RETURN confidence, role, count(*) AS maps
ORDER BY confidence, role;


// Open semantic work.
MATCH (m:Kb:CensusMap {rom:$rom})
OPTIONAL MATCH (mean:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout:m.layout, kind:'tbl', address:m.address})
WITH m, mean, s
WHERE coalesce(s.level, mean.level, 'candidate') = 'candidate'
  AND coalesce(s.summary, mean.summary, '') = ''
RETURN m.addr AS table, m.family AS family, m.width AS width,
       m.height AS height, m.storagetype AS storagetype,
       m.vmin AS vmin, m.vmax AS vmax
ORDER BY m.width DESC, table;


// Accessor catalog for one interpolation kernel. Supply $kernel as a
// lowercase eight-digit address.
MATCH (a:Kb:Function)-[x:CENSUS_ACCESS]->(m:Kb:CensusMap {rom:$rom})
MATCH (m)-[:CENSUS_VIA]->(w:Kb:CensusInterp)-[:CENSUS_KERNEL]->
      (:Kb:CensusInterp {layout:m.layout, role:'kernel', addr:$kernel})
RETURN a.address AS accessor, x.callsite AS callsite, m.addr AS table,
       w.addr AS wrapper, m.width AS width, m.height AS height,
       x.r4 AS r4, x.r5 AS r5, x.r6 AS r6,
       x.kind AS base_kind, x.verdict AS verdict
ORDER BY accessor, callsite, table;


// Data-flow findings that require review rather than silent collapse.
MATCH (a:Kb:Function)-[x:CENSUS_ACCESS]->(m:Kb:CensusMap {rom:$rom})
WHERE x.verdict IN ['selector', 'conflict', 'bt_only'] OR x.kind IN ['sp', 'dyn', 'gbrrel']
RETURN a.address AS accessor, x.callsite AS callsite, m.addr AS table,
       x.verdict AS verdict, x.kind AS base_kind,
       x.r4 AS r4, x.r5 AS r5, x.r6 AS r6
ORDER BY verdict, accessor, callsite, table;


// Flat maps. Fill values and saturated thresholds remain structurally
// indistinguishable until a code trace assigns a role.
MATCH (m:Kb:CensusMap {rom:$rom})
WHERE m.vmin = m.vmax
OPTIONAL MATCH (mean:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout:m.layout, kind:'tbl', address:m.address})
RETURN m.addr AS table, m.family AS family, m.width AS width,
       m.height AS height, m.storagetype AS storagetype,
       m.vmin AS value,
       coalesce(s.level, mean.level, 'candidate') AS confidence,
       coalesce(s.role, mean.role, 'table') AS role,
       coalesce(s.summary, mean.summary, '') AS semantics
ORDER BY value DESC, table;


// Shared axis contents. Nodes carry measured axis values, so list equality is
// an image-derived comparison rather than a semantic identity claim.
MATCH (m:Kb:CensusMap {rom:$rom})-[:CENSUS_AXIS_X|CENSUS_AXIS_Y]->(a:Kb:CensusAxis {rom:$rom})
WITH a.values AS values, collect(DISTINCT a.addr) AS axes,
     collect(DISTINCT a.storagetype) AS storagetypes,
     collect(DISTINCT m.addr) AS tables
WHERE size(tables) > 1
RETURN axes, storagetypes, tables, values
ORDER BY size(tables) DESC, axes;


// Maps with identical measured contents and geometry.
MATCH (m:Kb:CensusMap {rom:$rom})
WITH m.values_hash AS values_hash, m.width AS width,
     m.height AS height, m.storagetype AS storagetype,
     collect(m.addr) AS tables
WHERE size(tables) > 1
RETURN values_hash, width, height, storagetype, tables
ORDER BY size(tables) DESC, values_hash;


// Callers up to three levels above a reviewed accessor. Supply $layout (e.g.
// "7mfk") and integer $accessor (e.g. 246700 for 0x0003c3ac).
MATCH path=(caller:Kb:Function {layout:$layout})-[:CALL*1..3]->
           (:Kb:Function {layout:$layout, address:$accessor})
RETURN [node IN nodes(path) | node.address] AS chain, length(path) AS depth
ORDER BY depth, chain;


// PageRank on the call-only projection. Supply $layout (e.g. "7mfk"). Never
// run graph algorithms over all stored labels because shared locations
// dominate firmware call structure.
MATCH path=(:Kb:Function {layout:$layout})-[:CALL]->(:Kb:Function {layout:$layout})
WITH project(path) AS graph
CALL pagerank.get(graph) YIELD node, rank
OPTIONAL MATCH (s:Kb:Symbol {layout:$layout, kind:'fn'})-[:AT]->(node)
RETURN node.address AS address, s.name AS name, rank
ORDER BY rank DESC LIMIT 15;


// Concepts covered independently by more than one vendor dictionary.
MATCH (entry:VendorEntry {family:'HR'})
WHERE entry.concept <> ''
WITH entry.concept AS concept,
     collect(DISTINCT entry.vendor) AS vendors,
     collect(DISTINCT entry.name) AS names
WHERE size(vendors) > 1
RETURN concept, vendors, names
ORDER BY concept;


// Factory-only vendor entries eligible for stock-ROM comparison.
MATCH (entry:VendorEntry {family:'HR', origin:'factory'})
RETURN entry.vendor AS vendor, entry.name AS name, entry.group AS group,
       entry.dims AS dims, entry.axis_x AS axis_x,
       entry.axis_y AS axis_y, entry.concept AS concept
ORDER BY vendor, name;


// Documentary constants suitable for exact-image block-signature searches.
MATCH (fact:VendorFact {family:'HR', kind:'const'})
RETURN fact.vendor AS vendor, fact.subject AS subject,
       fact.value AS value, fact.units AS units,
       fact.applies_to AS applies_to, fact.anchor AS anchor,
       fact.statement AS statement
ORDER BY subject;


// Structural projection gaps.
MATCH (m:Kb:CensusMap {rom:$rom})
OPTIONAL MATCH (mean:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout:m.layout, kind:'tbl', address:m.address})
WITH m, coalesce(s.summary, mean.summary, '') AS semantics,
     coalesce(s.scale, mean.scale, '') AS scale_expr
WHERE m.storagetype IS NULL OR m.values_hash IS NULL
   OR (semantics <> '' AND scale_expr = '')
RETURN m.addr AS table, m.storagetype AS storagetype,
       m.values_hash AS values_hash, semantics, scale_expr
ORDER BY table;


// Maps with no structural access path.
MATCH (m:Kb:CensusMap {rom:$rom})
WHERE NOT (:Kb:Function)-[:CENSUS_ACCESS]->(m)
  AND NOT (m)-[:CENSUS_VIA]->(:Kb:CensusInterp {layout:m.layout})
OPTIONAL MATCH (mean:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout:m.layout, kind:'tbl', address:m.address})
RETURN m.addr AS table, m.family AS family,
       coalesce(s.role, mean.role, 'table') AS role,
       coalesce(s.level, mean.level, 'candidate') AS confidence,
       coalesce(s.summary, mean.summary, '') AS semantics
ORDER BY table;
