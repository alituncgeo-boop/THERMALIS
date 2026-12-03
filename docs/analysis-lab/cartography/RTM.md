# SCE gereksinim izlenebilirlik matrisi (RTM)

Kaynak: *THERMALIS SCE Master Development, Integration and Acceptance Directive (CP00–CP01 ara altyapı)*.
Kod yolları `src/thermalis/analysis/cartography/` altındadır; testler `tests/test_cartography_*.py`.
Durum: **U** = uygulandı ve test edildi · **K** = uygulandı, sahip kararı bekliyor · **D** = bilinçli olarak dışarıda.

| # | Gereksinim | Uygulama | Doğrulama (test) | Durum |
| --- | --- | --- | --- | --- |
| R01 | Genel API: `validate_map_spec`, `resolve_map_inputs`, `render_map`, `validate_map_artifacts` | `__init__.py`, `spec.py`, `resolve.py`, `pipeline.py`, `bundle.py` | render: `test_full_render_passes_qa_and_validation` | U |
| R02 | MapSpec sözleşmesi; bilinmeyen alan, yol/URL reddi; tüm bulgular | `spec.py` (`FIELDS`, `validate_map_spec`) | spec: `test_validation_reports_all_issues…`, `test_unknown_fields_rejected`, `test_paths_and_urls…`; docs: `test_map_spec_doc_lists_every_field` | U |
| R03 | Yedi bağımsız statü; motor onay/uygunluk/yetki vermez | `pipeline.statuses`, `bundle.validate_map_artifacts` | render: `test_status_invariants`, `test_self_granted_authorization_detected` | U |
| R04 | CP00 kuralları: ballpark işlem yok (yalnız yerel ön izleme), statü/sınırlılık/erişim kalıtımı | `resolve.coordinate_operation`, `resolve_map_inputs` | render: `test_unverified_coordinate_operation_is_blocked`, `test_provisional_overlay_only_marks_preview…`, `test_inherited_limitation_cannot_be_dropped`, `test_declared_acceptance_status_must_match`, `test_declared_access_class_must_match_inputs` | U |
| R05 | `SCIENTIFIC_ATLAS_V1` aday stili | `resources/styles/scientific_atlas_v1.json`, `render.py` | visual: 12 aday altın örnek | K (CE06) |
| R06 | Düzenler: wide_atlas, A3, A4, dergi | `resources/layouts.json` | visual: dört profil de kabul setinde | K (CE06) |
| R07 | Zorunlu pafta öğeleri | `qa.REQUIRED_ELEMENTS`, `render.Composer` | render: tam render QA; QA `element.*` | U |
| R08 | Üretim paftasında marka/logo/taslak/tarih yok; sınıf işareti | `qa.FORBIDDEN_SHEET_TERMS`, `DATE_PATTERN`, işaret denetimi | render: `test_forbidden_sheet_content_and_dates_fail_qa` | U |
| R09 | Palet QA: CIEDE2000, CVD, gri ton, anlam uyumu | `colorscience.py`, `symbology.palette_qa`, `check_palette_semantics` | color: `test_ciede2000_reference_pairs` (Sharma 2005), `test_registered_palettes_qa_consistent_with_status`, `test_palette_semantics_mismatch_refused` | U |
| R10 | Jet/rainbow yasak | `registry.PROHIBITED_PALETTES` | color: `test_prohibited_palettes_are_refused`; spec: `test_rainbow_palettes_prohibited`; CLI testi | U |
| R11 | Sağdan kapalı sınıflar; aralık dışı politika | `symbology.classified_mapping`, `ColorMapping.classify` | color: `test_classes_are_right_closed`, `test_lowest_bounded_class…`, `test_bounded_classes_require_explicit_policy` | U |
| R12 | Veri bağımlı sınırlar yalnız sunum; kayıtlı; karşılaştırmada yasak | `symbology.derive_presentation_breaks`, `spec.py` | color: `test_presentation_breaks_*`; spec: `test_data_dependent_classes_must_be_presentation_only`, karşılaştırma testleri | U |
| R13 | Maske farkında ekran yeniden örneklemesi; NaN/Inf değer olarak boyanmaz; boş tematik katman reddi | `layers.display_raster`, `qa.sheet_checks` | render: `test_nan_and_inf_never_drawn_as_values`, `test_all_nodata_raster_fails_qa`; color: `test_masked_states_are_never_classified` | U |
| R14 | Ayrı TR ve EN paftalar; sessiz geri düşüş yok; anahtar eşliği | `i18n.Translator`, `resources/translations.json` | render: `test_separate_tr_and_en_sheets`, `test_missing_translation_is_an_error_not_a_fallback`; spec: `test_sheet_translations_have_identical_keys…` | U |
| R15 | Ölçek çubuğu hatası ≤ 0,5 %, gerçek kuzey hatası ≤ 0,5° | `geo.scale_bar`, `geo.north_angle_deg`, `geo.north_angle_verification_deg`, `qa.sheet_checks` | geodesy: Vincenty ve TM yakınsaması karşılaştırmaları; render: `test_sheet_record_geodesy_within_tolerance` | U |
| R16 | PNG, PDF, SVG (taşınabilir + düzenlenebilir), TIFF; sRGB; belirlenimci | `export.py` | render: `test_full_render…` (6 profil × 2 dil), `test_rendering_is_byte_deterministic` | U |
| R17 | Üç kimlik katmanı; manifest; yerel yol/sır yok | `pipeline.render_map`, `bundle.manifest` | render: `test_manifest_has_three_identity_layers…`, `test_scientific_identity_independent_of_presentation`, `test_presentation_basis_edit_detected` | U |
| R18 | QA grupları (6) | `qa.py` | tüm render testleri | U |
| R19 | Hata kipi testleri | — | render: `test_failure_modes_block_rendering` (döndürülmüş, CRS yok, sabit, aykırı, negatif), atomik hata testi | U |
| R20 | Görsel regresyon, yalnız aday + sentetik altın örnekler | `tests/goldens/cartography/` | visual: `test_acceptance_case_matches_candidate_golden` | K (CE06) |
| R21 | İkinci şehir genellemesi (şehir mantığı yok) | `fixtures.py` (UTM 24N kuzey + özel TM güney yarıküre), İstanbul pilotu (yerel TM30) | visual: `elongate` vakaları; geodesy: `test_true_north_on_custom_southern_tm` | U |
| R22 | Kısıtlı çıktılar repo dışında; atomik yazım | `cli.default_out_root`, `qa.governance_checks`, `bundle.Stage` | render: `test_restricted_output_inside_repository_is_blocking`, `test_default_output_root_is_outside_repository`, `test_failed_render_leaves_no_partial_bundle`, `test_rerender_replaces_bundle_atomically` | U |
| R23 | Bağımsız bundle doğrulama ve kurcalama tespiti | `bundle.validate_map_artifacts`, `export.validate` | render: `test_tampered_artifact_detected`, `test_unlisted_file_detected` | U |
| R24 | HEAT/CP00 değişmez | CLI kaydı `thermalis/cli.py`'de | render: `test_heat_package_does_not_depend_on_cartography`; CP00 testleri | U |
| R25 | Konum haritası | `render.Composer` (yetkili `locator_country` katmanı) | sentetik vakalarda çizilir; gerçek veride `locator_context_missing` | K (ADR-CE-002, L1) |
| R26 | Belgeler: ADR, gerekçe, MapSpec, RTM, lisanslar, sınırlılıklar, görsel kabul | `docs/analysis-lab/cartography/` | docs: `test_cartography_docs.py` | U |
| R27 | CP01 / yeni LST algoritması / R2 yayını / DATA değişikliği | — | kapsam dışı (yönerge gereği) | D |
| R28 | Bilimsel kimlik seçilen alanı ve değişken anlamını içerir | `resolve.resolve_map_inputs` | review: `test_scientific_identity_includes_selected_field_and_variable`, `test_scientific_identity_records_raster_band` | U |
| R29 | Vektör temada geçerli aralık engelleyici | `qa.sheet_checks`, `render.Composer._thematic` | review: `test_vector_valid_range_is_enforced` | U |
| R30 | Yeniden izdüşümde maskeler ve sınıflar korunur | `layers.classify_to_codes`, `warp_codes_to_frame`, `warp_mask_to_grid` | review: `test_masks_are_reprojected_onto_thematic_output_grid`, `test_classified_reprojection_classifies_at_source_and_uses_mode` | U |
| R31 | Kaydedilen/yetkilendirilen koordinat işlemi birebir uygulanır | `resolve.coordinate_operation`, `resolve.transform_vector`, `layers.operation_warp_options` | review: `test_authorized_transformation_is_bound_to_recorded_pipeline`, `test_unbound_authorized_transformation_is_refused` | U |
| R32 | Karşılaştırma grubu üretimde doğrulanır | `pipeline.comparison_group_record`, `render_comparison_group` | review: `test_comparison_group_member_requires_group_validation`, `test_comparison_group_signature_recorded` | U |
| R33 | Kategorik palet QA paftadaki renklerde | `symbology.palette_qa(selected_indices)` | review: `test_categorical_palette_qa_uses_selected_colours`, `test_pipeline_passes_category_colour_indices_to_palette_qa` | U |
| R34 | DATA sınırlılıklarının tamamı kalıtılır | `resolve.source_limitations` | review: `test_all_source_limitations_are_inherited` | U |
| R35 | Bundle yolu sınırlı; değiştirme hatasında geri alma | `bundle._confined`, `bundle.Stage.commit`, `bundle.recover_interrupted` | review: `test_manifest_paths_confined_to_bundle`, `test_failed_replacement_restores_previous_bundle`, `test_interrupted_replacement_recovered_on_next_stage` | U |
| R36 | MapSpec tür denetimleri (ref listeleri, geometri türü) | `spec.validate_map_spec` | review: `test_non_list_reference_fields_are_validation_errors`, `test_geometry_type_must_match_thematic_kind` | U |
