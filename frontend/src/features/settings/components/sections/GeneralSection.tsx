import { Link } from '@tanstack/react-router';
import { useEffect, useId, useState } from 'react';
import { Button } from '../../../../components/ui/Button';
import { ChoiceList } from '../../../../components/ui/ChoiceList';
import { PageHeader } from '../../../../components/ui/PageHeader';
import { Row } from '../../../../components/ui/Row';
import { RowGroup } from '../../../../components/ui/RowGroup';
import { SegmentedControl } from '../../../../components/ui/SegmentedControl';
import { Switch } from '../../../../components/ui/Switch';
import { setTierLive, type WizardTier } from '../../../../lib/data/domains/setup';
import { useStore } from '../../../../lib/store/store';
import type { Theme } from '../../../../lib/ui/theme';

const TIERS: { value: WizardTier; name: string; description: string }[] = [
  {
    value: 'lightning',
    name: 'Lightning',
    description: 'The shortest setup: provider and safety.',
  },
  { value: 'recommended', name: 'Recommended', description: 'Provider, safety, and memory.' },
  {
    value: 'enhanced',
    name: 'Enhanced',
    description: 'Also integrations, such as Google and Slack.',
  },
  {
    value: 'power',
    name: 'Power',
    description: 'Every step, including the advanced controls.',
  },
];

const THEMES: { value: Theme; label: string }[] = [
  { value: 'dark', label: 'Dark' },
  { value: 'light', label: 'Light' },
  { value: 'auto', label: 'Same as system' },
];

/** How Hachi looks, how much it shows, and its setup. */
export default function GeneralSection() {
  const operatorId = useId();
  const operator = useStore((s) => s.operator);
  const toggleOperator = useStore((s) => s.toggleOperator);
  const theme = useStore((s) => s.theme);
  const setTheme = useStore((s) => s.setTheme);
  const openSetup = useStore((s) => s.openSetup);
  const savedTier = useStore((s) => s.setup.tier);

  // Loading the setup again can't show the old tier while the new one is on its way.
  const [pendingTier, setPendingTier] = useState<WizardTier | null>(null);
  useEffect(() => {
    if (savedTier === pendingTier) setPendingTier(null);
  }, [savedTier, pendingTier]);
  const tier = pendingTier ?? savedTier;

  function chooseTier(next: WizardTier) {
    setPendingTier(next);
    void setTierLive(next);
  }

  return (
    <>
      <PageHeader title="General" intro="How Hachi looks and behaves." />

      <RowGroup>
        <Row label="Theme">
          <SegmentedControl label="Theme" options={THEMES} value={theme} onChange={setTheme} />
        </Row>
        <Row
          label="Operator view"
          note="Show tool signatures and advanced controls, and expand action cards by default."
          htmlFor={operatorId}
        >
          <Switch id={operatorId} checked={operator} onChange={toggleOperator} />
        </Row>
        <Row label="Setup" note="Go through the first steps again.">
          <Button variant="secondary" size="sm" onClick={openSetup}>
            Run setup
          </Button>
        </Row>
      </RowGroup>

      <RowGroup
        title="Setup tier"
        note={
          <>
            Which steps your setup covers. A tier turns nothing on or off: every one has memory,
            integrations, and the advanced controls. This is separate from the safety level in{' '}
            <Link to="/settings/permissions">Permissions</Link>.
          </>
        }
      >
        <ChoiceList label="Setup tier" options={TIERS} value={tier} onChange={chooseTier} />
      </RowGroup>

      {(tier === 'enhanced' || tier === 'power') && (
        <RowGroup>
          <Row label="Google, Slack, and more" note="Connect the accounts that Hachi can use.">
            <Link to="/integrations">Open Integrations</Link>
          </Row>
        </RowGroup>
      )}
    </>
  );
}
