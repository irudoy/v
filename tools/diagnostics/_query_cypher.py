"""Cypher query definitions for the read-only diagnostic Memgraph layer."""

from __future__ import annotations

STATIC_BINDING_QUERY = """
MATCH (binding:Kb:DiagnosticBinding)-[:BINDS_DIAGNOSTIC]->(diagnostic)
MATCH (binding)-[:BINDS_SYMBOL]->(firmware:Kb:Symbol)
WITH binding, diagnostic, firmware,
     toLower(
       coalesce(binding.diagnostic_name, '') + ' ' +
       coalesce(binding.diagnostic_key, '') + ' ' +
       coalesce(binding.kind, '') + ' ' +
       coalesce(binding.note, '') + ' ' +
       coalesce(binding.firmware_addr, '')
     ) AS search_text
WHERE ($rom = '' OR binding.rom = $rom)
  AND (
    $term = ''
    OR (
      $is_identifier
      AND (
        toLower(binding.diagnostic_key) = $identifier
        OR toLower(binding.firmware_addr) = $identifier
      )
    )
    OR (NOT $is_identifier AND search_text CONTAINS toLower($term))
  )
RETURN binding.rom AS rom,
       binding.kind AS kind,
       [binding.firmware_label] AS firmware_labels,
       binding.firmware_addr AS firmware_addr,
       binding.diagnostic_label AS diagnostic_label,
       binding.diagnostic_key AS diagnostic_key,
       binding.diagnostic_name AS diagnostic_name,
       binding.confidence AS confidence,
       binding.firmware_confidence_prop AS firmware_confidence_prop,
       binding.firmware_confidence AS firmware_confidence,
       binding.applicability AS applicability,
       binding.rom_scope AS rom_scope,
       binding.priority AS priority,
       binding.source_claim_label AS source_claim_label,
       binding.source_claim_id AS source_claim_id,
       binding.source_applicability AS source_applicability,
       binding.source_verification AS source_verification,
       binding.source_dataset_id AS source_dataset_id,
       binding.evidence AS evidence,
       binding.note AS note
ORDER BY priority DESC, rom, diagnostic_key, firmware_addr
LIMIT $limit
"""

DTC_EXISTS_QUERY = """
MATCH (code:DtcCode {code:$code})
RETURN code.code AS code
"""

DTC_DESCRIPTOR_QUERY = """
MATCH (descriptor:RomDtcDescriptor)-[:ENCODES]->(code:DtcCode {code:$code})
MATCH (descriptor)-[:IN_ROM]->(rom:Rom)
RETURN DISTINCT rom.id AS rom,
       descriptor.index AS index,
       descriptor.record_addr AS record_addr,
       descriptor.attribute_addr AS attribute_addr,
       descriptor.attribute_hex AS attribute_hex
ORDER BY rom, index
"""

DTC_DEFINITION_QUERY = """
MATCH (definition:DtcDefinition)-[:DEFINES]->(:DtcCode {code:$code})
OPTIONAL MATCH (definition)-[:RESTS_ON]->(fragment:SourceFragment)
RETURN DISTINCT definition.title AS title,
       definition.native_code AS native_code,
       definition.ecu_id AS ecu_id,
       definition.applicability_status AS applicability,
       definition.dataset_id AS dataset_id,
       fragment.document_id AS document_id,
       fragment.pdf_page AS pdf_page,
       fragment.page_label AS page_label
ORDER BY dataset_id, document_id, pdf_page, title
"""

DTC_DETAIL_QUERY = """
MATCH (detail:SourceFragment)-[:DESCRIBES_DTC]->(code:DtcCode {code:$code})
WHERE detail.kind = 'dtc_detail'
  AND (
    $include_mentions
    OR toUpper(coalesce(detail.heading, '')) CONTAINS code.code
  )
RETURN DISTINCT detail.heading AS heading,
       detail.document_id AS document_id,
       detail.pdf_page AS pdf_page,
       detail.page_label AS page_label,
       detail.dataset_id AS dataset_id,
       toUpper(coalesce(detail.heading, '')) CONTAINS code.code AS primary,
       CASE WHEN $include_detail_text THEN detail.text ELSE null END AS text
ORDER BY primary DESC, document_id, pdf_page
"""

DTC_SEARCH_QUERY = """
MATCH (definition:DtcDefinition)-[:DEFINES]->(code:DtcCode)
OPTIONAL MATCH (definition)-[:RESTS_ON]->(fragment:SourceFragment)
WITH definition, code, fragment,
     toLower(
       coalesce(code.code, '') + ' ' +
       coalesce(definition.title, '') + ' ' +
       coalesce(definition.native_code, '')
     ) AS search_text
WITH definition, code, fragment,
     search_text CONTAINS toLower($term) AS name_match,
     any(phrase IN $phrases WHERE search_text CONTAINS phrase) AS semantic_match,
     any(alias IN $aliases WHERE search_text CONTAINS alias) AS alias_match
WHERE name_match OR semantic_match OR alias_match
RETURN DISTINCT code.code AS code,
       definition.title AS title,
       definition.native_code AS native_code,
       definition.ecu_id AS ecu_id,
       definition.applicability_status AS applicability,
       definition.dataset_id AS dataset_id,
       fragment.document_id AS document_id,
       fragment.pdf_page AS pdf_page,
       fragment.page_label AS page_label,
       CASE
         WHEN name_match THEN 'name'
         WHEN semantic_match THEN 'semantics'
         ELSE 'alias'
       END AS match_scope
ORDER BY
  CASE definition.applicability_status
    WHEN 'exact_manual' THEN 0
    WHEN 'homologous_community' THEN 1
    WHEN 'homologous_profile' THEN 2
    WHEN 'nissan_family_candidate' THEN 3
    WHEN 'generic_legacy' THEN 4
    ELSE 9
  END,
  CASE WHEN coalesce(definition.ecu_id, '') ENDS WITH ':ecm' THEN 0 ELSE 1 END,
  code, title, dataset_id
LIMIT $limit
"""

MONITOR_QUERY = """
MATCH (definition:ParameterDefinition)-[:DEFINES]->(parameter:DiagnosticParameter)
WITH definition, parameter,
     toLower(
       coalesce(definition.name, '') + ' ' +
       coalesce(definition.external_id, '')
     ) AS name_text,
     toLower(
       coalesce(definition.name, '') + ' ' +
       coalesce(definition.external_id, '') + ' ' +
       coalesce(definition.description, '') + ' ' +
       coalesce(definition.conditions, '') + ' ' +
       coalesce(definition.remarks, '') + ' ' +
       coalesce(definition.formula, '')
     ) AS semantic_text
WITH definition, parameter,
     (
       name_text CONTAINS toLower($term)
     ) AS name_match,
     (
       any(phrase IN $phrases WHERE semantic_text CONTAINS phrase)
     ) AS semantic_match,
     any(alias IN $aliases WHERE semantic_text CONTAINS alias) AS alias_match
WHERE (
    $is_identifier
    AND (
      toLower(replace(
        toLower(coalesce(definition.external_id, '')), '0x', ''
      )) = $identifier
      OR toLower(coalesce(definition.request_hex, '')) = $identifier
    )
  )
  OR (
    NOT $is_identifier
    AND (name_match OR semantic_match OR alias_match)
  )
OPTIONAL MATCH (request:DiagnosticRequest)-[:RETURNS]->(parameter)
WHERE request.dataset_id = definition.dataset_id
OPTIONAL MATCH (definition)-[:RESTS_ON]->(fragment:SourceFragment)
OPTIONAL MATCH (request)-[:RESTS_ON]->(request_fragment:SourceFragment)
WITH parameter, definition, fragment,
     name_match, semantic_match, alias_match,
     collect(DISTINCT CASE WHEN request IS NULL THEN null ELSE {
       id:request.id, request_hex:request.request_hex,
       service_id:request.service_id, protocol:request.protocol,
       applicability:request.applicability_status,
       verification:request.verification_status,
       dataset_id:request.dataset_id,
       document_id:request_fragment.document_id,
       pdf_page:request_fragment.pdf_page
     } END) AS requests
RETURN parameter.id AS parameter_id,
       definition.name AS name,
       definition.ecu_id AS ecu_id,
       definition.external_id AS external_id,
       definition.request_hex AS definition_request,
       definition.unit AS unit,
       definition.description AS description,
       definition.conditions AS conditions,
       definition.remarks AS remarks,
       definition.formula AS formula,
       definition.factor AS factor,
       definition.addend AS addend,
       definition.protocol AS protocol,
       definition.applicability_status AS applicability,
       definition.verification_status AS verification,
       definition.dataset_id AS dataset_id,
       fragment.document_id AS document_id,
       fragment.pdf_page AS pdf_page,
       CASE
         WHEN $is_identifier THEN 'identifier'
         WHEN name_match THEN 'name'
         WHEN semantic_match THEN 'semantics'
         ELSE 'alias'
       END AS match_scope,
       requests
ORDER BY
  CASE definition.applicability_status
    WHEN 'exact_manual' THEN 0
    WHEN 'homologous_community' THEN 1
    WHEN 'homologous_profile' THEN 2
    WHEN 'nissan_family_candidate' THEN 3
    WHEN 'generic_legacy' THEN 4
    ELSE 9
  END,
  CASE WHEN coalesce(definition.ecu_id, '') ENDS WITH ':ecm' THEN 0 ELSE 1 END,
  CASE
    WHEN $is_identifier THEN 0
    WHEN name_match THEN 0
    WHEN semantic_match THEN 1
    ELSE 2
  END,
  definition_request, name, dataset_id
LIMIT $limit
"""

CAN_QUERY = """
MATCH (signal:CanSignal)
OPTIONAL MATCH (definition:CanSignalDefinition)-[:DEFINES]->(signal)
OPTIONAL MATCH (definition)-[:TRANSMITTER]->(transmitter:Ecu)
OPTIONAL MATCH (definition)-[:RECEIVER]->(receiver:Ecu)
OPTIONAL MATCH (definition)-[:RESTS_ON]->(fragment:SourceFragment)
OPTIONAL MATCH
  (fragment)-[:IN_DOCUMENT]->(:SourceDocument)-[:IN_PACK]->(pack:SourcePack)
WITH signal, definition, fragment, pack,
     collect(DISTINCT transmitter.id) AS transmitters,
     collect(DISTINCT receiver.id) AS receivers
WITH signal,
     collect(DISTINCT CASE WHEN definition IS NULL THEN null ELSE {
       id:definition.id, name:definition.name,
       vehicle_id:definition.vehicle_id, bus:definition.bus,
       can_id:definition.can_id, transmitters:transmitters,
       receivers:receivers, dataset_id:definition.dataset_id,
       applicability:pack.applicability_status,
       source_kind:pack.kind, source_tier:pack.source_tier,
       binding_status:definition.binding_status,
       document_id:fragment.document_id, pdf_page:fragment.pdf_page
     } END) AS definitions
OPTIONAL MATCH (binding:CanSignalBinding)-[:BINDS_SIGNAL]->(signal)
OPTIONAL MATCH (binding)-[:BINDS_FRAME]->(frame:CanFrame)
OPTIONAL MATCH (binding)-[:RESTS_ON]->(binding_fragment:SourceFragment)
WITH signal, definitions,
     collect(DISTINCT CASE WHEN binding IS NULL THEN null ELSE {
       id:binding.id,
       vehicle_id:coalesce(binding.vehicle_id, frame.vehicle_id),
       bus:coalesce(binding.bus, frame.bus), can_id:frame.can_id,
       byte_offset:binding.byte_offset, bit_offset:binding.bit_offset,
       bit_length:binding.bit_length, byte_order:binding.byte_order,
       signed:binding.signed, factor:binding.factor,
       addend:binding.addend, unit:binding.unit,
       verification:binding.verification_status,
       applicability:binding.applicability_status,
       dataset_id:binding.dataset_id,
       document_id:binding_fragment.document_id,
       pdf_page:binding_fragment.pdf_page
     } END) AS bindings
WHERE toLower(coalesce(signal.name, '')) CONTAINS toLower($term)
   OR any(definition IN definitions WHERE
       toLower(coalesce(definition.name, '')) CONTAINS toLower($term)
       OR toLower(coalesce(definition.can_id, '')) = toLower($can_id))
   OR any(phrase IN $phrases WHERE
       toLower(coalesce(signal.name, '')) CONTAINS phrase
       OR any(definition IN definitions WHERE
         toLower(coalesce(definition.name, '')) CONTAINS phrase))
   OR any(alias IN $aliases WHERE
     toLower(coalesce(signal.name, '')) CONTAINS alias
     OR any(definition IN definitions WHERE
       toLower(coalesce(definition.name, '')) CONTAINS alias))
   OR any(binding IN bindings WHERE
       toLower(coalesce(binding.can_id, '')) = toLower($can_id))
RETURN signal.id AS signal_id, signal.name AS signal, definitions, bindings
ORDER BY
  CASE
    WHEN any(definition IN definitions WHERE
      definition.applicability = 'exact_manual')
      OR any(binding IN bindings WHERE
        binding.applicability = 'exact_manual') THEN 0
    WHEN any(definition IN definitions WHERE
      definition.applicability = 'homologous_community')
      OR any(binding IN bindings WHERE
        binding.applicability = 'homologous_community') THEN 1
    WHEN any(definition IN definitions WHERE
      definition.applicability = 'homologous_profile')
      OR any(binding IN bindings WHERE
        binding.applicability = 'homologous_profile') THEN 2
    WHEN any(definition IN definitions WHERE
      definition.applicability = 'nissan_family_candidate')
      OR any(binding IN bindings WHERE
        binding.applicability = 'nissan_family_candidate') THEN 3
    WHEN any(definition IN definitions WHERE
      definition.applicability = 'generic_legacy')
      OR any(binding IN bindings WHERE
        binding.applicability = 'generic_legacy') THEN 4
    ELSE 9
  END,
  signal
LIMIT $limit
"""

OPERATION_QUERY = """
MATCH (operation:DiagnosticOperation)
WITH operation,
     toLower(coalesce(operation.name, '')) AS name_text,
     toLower(
       coalesce(operation.name, '') + ' ' +
       coalesce(operation.description, '') + ' ' +
       coalesce(operation.conditions, '') + ' ' +
       coalesce(operation.usage, '')
     ) AS semantic_text
WITH operation,
     name_text CONTAINS toLower($term) AS name_match,
     toLower(coalesce(operation.kind, '')) CONTAINS $kind_term AS kind_match,
     any(phrase IN $phrases WHERE semantic_text CONTAINS phrase)
       AS semantic_match,
     any(alias IN $aliases WHERE semantic_text CONTAINS alias) AS alias_match
WHERE name_match OR kind_match OR semantic_match OR alias_match
OPTIONAL MATCH (operation)-[:RESTS_ON]->(fragment:SourceFragment)
RETURN operation.name AS name,
       operation.kind AS kind,
       operation.ecu_id AS ecu_id,
       operation.description AS description,
       operation.conditions AS conditions,
       operation.usage AS usage,
       operation.protocol AS protocol,
       operation.request_hex AS request_hex,
       operation.read_only AS read_only,
       operation.executable AS executable,
       operation.applicability_status AS applicability,
       operation.dataset_id AS dataset_id,
       fragment.document_id AS document_id,
       fragment.pdf_page AS pdf_page,
       CASE
         WHEN name_match THEN 'name'
         WHEN kind_match THEN 'kind'
         WHEN semantic_match THEN 'semantics'
         ELSE 'alias'
       END AS match_scope
ORDER BY
  CASE operation.applicability_status
    WHEN 'exact_manual' THEN 0
    WHEN 'homologous_community' THEN 1
    WHEN 'homologous_profile' THEN 2
    WHEN 'nissan_family_candidate' THEN 3
    WHEN 'generic_legacy' THEN 4
    ELSE 9
  END,
  CASE WHEN coalesce(operation.ecu_id, '') ENDS WITH ':ecm' THEN 0 ELSE 1 END,
  CASE
    WHEN name_match OR kind_match THEN 0
    WHEN semantic_match THEN 1
    ELSE 2
  END,
  kind, name, dataset_id
LIMIT $limit
"""

COVERAGE_QUERY = """
MATCH (rom:Rom)<-[:IN_ROM]-(descriptor:RomDtcDescriptor)-[:ENCODES]->(code:DtcCode)
WITH rom, count(descriptor) AS descriptors, count(DISTINCT code) AS unique_codes,
     collect(DISTINCT code) AS codes
UNWIND codes AS code
OPTIONAL MATCH (definition:DtcDefinition)-[:DEFINES]->(code)
WITH rom, descriptors, unique_codes,
     count(DISTINCT CASE WHEN definition IS NOT NULL THEN code END) AS documented_codes,
     count(DISTINCT CASE
       WHEN definition.applicability_status = 'exact_manual'
        AND definition.ecu_id ENDS WITH ':ecm' THEN code END
     ) AS exact_manual_codes
RETURN rom.id AS rom, descriptors, unique_codes, documented_codes,
       exact_manual_codes,
       toFloat(exact_manual_codes) * 100.0 / unique_codes AS exact_manual_percent
ORDER BY rom
"""

SOURCE_COVERAGE_QUERY = """
MATCH (pack:SourcePack)
OPTIONAL MATCH (document:SourceDocument)-[:IN_PACK]->(pack)
OPTIONAL MATCH (fragment:SourceFragment)-[:IN_DOCUMENT]->(document)
RETURN pack.id AS dataset_id, pack.kind AS kind, pack.title AS title,
       pack.applicability_status AS applicability,
       count(DISTINCT document) AS documents,
       count(DISTINCT fragment) AS fragments
ORDER BY dataset_id
"""

CONFLICT_QUERY = """
MATCH (request:DiagnosticRequest)-[:RETURNS]->(parameter:DiagnosticParameter)
      <-[:DEFINES]-(definition:ParameterDefinition)
WHERE request.service_id = '0x22'
  AND coalesce(request.request_hex, '') <> ''
  AND (definition.formula IS NOT NULL OR definition.factor IS NOT NULL)
WITH DISTINCT request.request_hex AS request_hex, definition
WITH request_hex,
     collect(DISTINCT {
       dataset_id:definition.dataset_id, name:definition.name,
       formula:definition.formula, factor:definition.factor,
       addend:definition.addend, unit:definition.unit,
       verification:definition.verification_status
     }) AS definitions
RETURN request_hex, definitions
ORDER BY request_hex
"""

DBC_QUERY = """
MATCH (binding:CanSignalBinding)-[:BINDS_SIGNAL]->(signal:CanSignal)
MATCH (binding)-[:BINDS_FRAME]->(frame:CanFrame)
WHERE binding.verification_status = 'hardware_verified'
OPTIONAL MATCH (definition:CanFrameDefinition)-[:DEFINES]->(frame)
RETURN frame.can_id AS can_id,
       max(coalesce(definition.dlc, binding.byte_offset + binding.byte_length)) AS dlc,
       signal.name AS signal_name,
       binding.byte_offset AS byte_offset,
       binding.bit_offset AS bit_offset,
       binding.bit_length AS bit_length,
       binding.byte_order AS byte_order,
       binding.signed AS signed,
       binding.factor AS factor,
       binding.addend AS addend,
       binding.unit AS unit
ORDER BY can_id, byte_offset, bit_offset, signal_name
"""
