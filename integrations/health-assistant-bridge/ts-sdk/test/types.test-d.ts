// Type-level proof for the generic ReadEnvelope (B1.1/B1.3): the schema-derived
// envelope must specialize to the list route's item component.
import type {
  Medication,
  ObservationPoint,
  ReadEnvelope,
} from "../src/generated-models";

const medications: ReadEnvelope<Medication> = {
  data: [],
  cached_at: "2026-10-16T09:24:00+00:00",
};
const medicationRow: Medication | undefined = medications.data[0];

const observations: ReadEnvelope<ObservationPoint> = {
  data: [],
  cached_at: "2026-10-16T09:24:00+00:00",
};
const observationRow: ObservationPoint | undefined = observations.data[0];

const plain: ReadEnvelope = {
  data: [],
  cached_at: "2026-10-16T09:24:00+00:00",
};

// @ts-expect-error data must be Medication[], not an arbitrary object
const wrong: ReadEnvelope<Medication> = { data: [{ id: 1 }], cached_at: "x" };

export { medicationRow, observationRow, plain, wrong };
