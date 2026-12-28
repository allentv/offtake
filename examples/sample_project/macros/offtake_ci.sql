# CI schema isolation (see docs/ci.md).
# - generate_schema_name: use the custom schema name EXACTLY (Cloud-style
#   ephemeral schema) instead of dbt's default target-prefixed behavior.
# - offtake_drop_ci_schema: idempotent cleanup for `offtake ci cleanup --pr`.
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}

{% macro offtake_drop_ci_schema(schema_name) -%}
    {% do run_query("drop schema if exists " ~ schema_name ~ " cascade") %}
{%- endmacro %}
