import { PersonaEditorPage } from '../../components/settings/personas/PersonaEditorPage';
import { PersonaListPage } from '../../components/settings/personas/PersonaListPage';

/**
 * User settings persona routes (plan 87c §4.9). The full-page editor is a
 * sibling route, never a modal. The shared implementation lives in
 * `components/settings/personas`; the admin surfaces reuse it with a scope.
 */
export function Personas() {
  return <PersonaListPage scope="user" />;
}

export function PersonaEditor() {
  return <PersonaEditorPage scope="user" />;
}
