"""THERMALIS Scientific Cartographic Engine (SCE) — ortak, şehirden ve analizden bağımsız bilimsel kartografik üretim.

İlke: bilimsel analiz sonucu hesaplar; bilimsel kartografya sonucu iletir. Motor bilimsel değerleri, yöntemleri,
kabul statülerini veya kaynak verileri DEĞİŞTİRMEZ; sahip onayı veya yayın yetkisi ÜRETMEZ.

Genel arayüz (bkz. docs/analysis-lab/cartography/README.md):
    validate_map_spec(spec)            → doğrulanmış, normalize MapSpec
    resolve_map_inputs(spec, context)  → yetkili girdiler, kapılar, erişim sınıfı
    render_map(spec, context, out_root)→ atomik harita demeti (manifest + QA)
    validate_map_artifacts(bundle_dir) → dışa aktarım/manifest bütünlüğü
"""

from __future__ import annotations

ENGINE_ID = "thermalis.cartography.engine"
ENGINE_VERSION = "0.1.0"

__all__ = ["ENGINE_ID", "ENGINE_VERSION", "validate_map_spec", "resolve_map_inputs", "render_map",
           "render_comparison_group", "validate_map_artifacts"]


def __getattr__(name: str):  # ağır modüller (matplotlib, GDAL) yalnız gerektiğinde yüklenir
    if name == "validate_map_spec":
        from .spec import validate_map_spec
        return validate_map_spec
    if name == "resolve_map_inputs":
        from .resolve import resolve_map_inputs
        return resolve_map_inputs
    if name == "render_map":
        from .pipeline import render_map
        return render_map
    if name == "render_comparison_group":
        from .pipeline import render_comparison_group
        return render_comparison_group
    if name == "validate_map_artifacts":
        from .bundle import validate_map_artifacts
        return validate_map_artifacts
    raise AttributeError(name)
