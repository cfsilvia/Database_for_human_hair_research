"""Store participant BMI from the height and weight questionnaire responses."""

from alembic import op
import sqlalchemy as sa


revision = "74e57fb913ad"
down_revision = "3e8c4f6b205a"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("participants", sa.Column("bmi", sa.Numeric(), nullable=True))
    op.add_column("participants", sa.Column("bmi_category", sa.Text(), nullable=True))

    op.execute("""
        CREATE FUNCTION refresh_participant_bmi(target_id integer) RETURNS void
        LANGUAGE plpgsql SET extra_float_digits = 3 AS $$
        DECLARE
            height_cm numeric;
            weight_kg numeric;
            height_squared numeric;
            scaled_weight numeric;
        BEGIN
            -- Serialize refreshes before reading the two responses.
            PERFORM id FROM participants WHERE id = target_id FOR NO KEY UPDATE;

            WITH measurements AS (
                SELECT DISTINCT ON (c.code) c.code, r.value_numeric
                FROM questionnaire_sessions s
                JOIN questionnaires q ON q.id = s.questionnaire_id
                JOIN responses r ON r.session_id = s.id
                JOIN question_variants v ON v.id = r.question_variant_id
                JOIN canonical_questions c ON c.id = v.canonical_question_id
                    AND c.questionnaire_id = q.id
                WHERE s.participant_id = target_id
                  AND q.code = 'first-questionnaire'
                  AND c.code IN ('DEMOG_HEALTH_09', 'DEMOG_HEALTH_10')
                  AND (r.value_numeric IS NOT NULL OR NULLIF(r.value_text, '') IS NOT NULL)
                ORDER BY c.code, r.id
            ), positive_measurements AS (
                SELECT code, value_numeric::text::numeric AS value
                FROM measurements
                WHERE value_numeric > 0 AND value_numeric < 'Infinity'::double precision
            )
            SELECT max(value) FILTER (WHERE code = 'DEMOG_HEALTH_09'),
                   max(value) FILTER (WHERE code = 'DEMOG_HEALTH_10')
            INTO height_cm, weight_kg
            FROM positive_measurements;

            height_squared := height_cm * height_cm;
            scaled_weight := weight_kg * 10000;

            UPDATE participants
            SET bmi = scaled_weight / height_squared,
                bmi_category = CASE
                    WHEN scaled_weight IS NULL OR height_squared IS NULL THEN NULL
                    WHEN scaled_weight < 18.5 * height_squared THEN 'Underweight'
                    WHEN scaled_weight < 25 * height_squared THEN 'Normal weight'
                    WHEN scaled_weight < 30 * height_squared THEN 'Overweight'
                    ELSE 'Obesity'
                END
            WHERE id = target_id;
        END;
        $$
    """)
    op.execute("""
        CREATE FUNCTION refresh_bmi_from_response() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            old_session integer;
            old_variant integer;
            new_session integer;
            new_variant integer;
            target_id integer;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                old_session := OLD.session_id;
                old_variant := OLD.question_variant_id;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                new_session := NEW.session_id;
                new_variant := NEW.question_variant_id;
            END IF;

            FOR target_id IN
                SELECT DISTINCT s.participant_id
                FROM (VALUES (old_session, old_variant), (new_session, new_variant))
                     AS changed(session_id, variant_id)
                JOIN questionnaire_sessions s ON s.id = changed.session_id
                JOIN questionnaires q ON q.id = s.questionnaire_id
                JOIN question_variants v ON v.id = changed.variant_id
                JOIN canonical_questions c ON c.id = v.canonical_question_id
                    AND c.questionnaire_id = q.id
                WHERE q.code = 'first-questionnaire'
                  AND c.code IN ('DEMOG_HEALTH_09', 'DEMOG_HEALTH_10')
                ORDER BY s.participant_id
            LOOP
                PERFORM refresh_participant_bmi(target_id);
            END LOOP;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER refresh_bmi_after_response_change
        AFTER INSERT OR UPDATE OF value_numeric, value_text, session_id, question_variant_id
        OR DELETE ON responses
        FOR EACH ROW EXECUTE FUNCTION refresh_bmi_from_response()
    """)
    op.execute("SELECT refresh_participant_bmi(id) FROM participants ORDER BY id")


def downgrade():
    op.execute("DROP TRIGGER refresh_bmi_after_response_change ON responses")
    op.execute("DROP FUNCTION refresh_bmi_from_response()")
    op.execute("DROP FUNCTION refresh_participant_bmi(integer)")
    op.drop_column("participants", "bmi_category")
    op.drop_column("participants", "bmi")
