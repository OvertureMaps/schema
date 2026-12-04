"""A RootModel over a feature generates the same output as the bare feature.

`extract_model_spec` extracts a union- or model-rooted RootModel as its
root, so under the same entry point both PySpark and Markdown generation
see the same spec. The wrappers here have no docstring, so even the page
description is the root's own and the output matches byte for byte.
"""

import pytest
from codegen_test_support import FeatureWithDict, TestEnumDiscriminatorUnion
from pydantic import RootModel

from overture.schema.codegen.extraction.specs import ModelSpec
from overture.schema.codegen.markdown.pipeline import generate_markdown_pages
from overture.schema.codegen.pyspark.pipeline import generate_pyspark_modules
from overture.schema.codegen.spec_discovery import extract_model_spec
from overture.schema.system.discovery import ModelKey

# An empty schema root admits the `overture.schema.system` types the model
# fixture pulls in, which a `codegen_test_support` root would reject.
_SCHEMA_ROOT = ""


class UndocumentedVehicleUnion(RootModel[TestEnumDiscriminatorUnion]):
    pass


class UndocumentedFeatureWithDict(RootModel[FeatureWithDict]):
    pass


_CASES = [
    pytest.param(
        "VehicleUnion", TestEnumDiscriminatorUnion, UndocumentedVehicleUnion, id="union"
    ),
    pytest.param(
        "FeatureWithDict", FeatureWithDict, UndocumentedFeatureWithDict, id="model"
    ),
]


def _spec(entry_point_name: str, entry: object) -> ModelSpec:
    key = ModelKey(
        name=entry_point_name.lower(),
        entry_point=f"codegen_test_support:{entry_point_name}",
        tags=frozenset({"overture:theme=transportation"}),
    )
    spec = extract_model_spec(key, entry)
    assert spec is not None
    return spec


@pytest.mark.parametrize(("entry_point_name", "bare", "wrapper"), _CASES)
def test_wrapped_feature_generates_the_bare_pyspark_modules(
    entry_point_name: str, bare: object, wrapper: type[RootModel]
) -> None:
    wrapped = generate_pyspark_modules([_spec(entry_point_name, wrapper)])
    unwrapped = generate_pyspark_modules([_spec(entry_point_name, bare)])

    assert wrapped.source
    assert wrapped == unwrapped


@pytest.mark.parametrize(("entry_point_name", "bare", "wrapper"), _CASES)
def test_wrapped_feature_generates_the_bare_markdown_pages(
    entry_point_name: str, bare: object, wrapper: type[RootModel]
) -> None:
    wrapped = generate_markdown_pages([_spec(entry_point_name, wrapper)], _SCHEMA_ROOT)
    unwrapped = generate_markdown_pages([_spec(entry_point_name, bare)], _SCHEMA_ROOT)

    assert any(page.is_model for page in wrapped)
    assert wrapped == unwrapped
