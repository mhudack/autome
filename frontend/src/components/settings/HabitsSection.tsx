import { Item, ItemHead } from './SettingsKit'
import { Switch } from '../common/Switch'
import { useHabitsEnabled, useSetHabitsEnabled } from '../../hooks/useHabits'

/**
 * Settings → Dashboard → Habits (HUD-435). On unless turned off. Off hides
 * the dashboard card, the menu item and the page, and the habit tools for AI
 * assistants; every habit and its history is kept, and on brings it all back.
 */
export function HabitsSection() {
  const enabled = useHabitsEnabled()
  const setEnabled = useSetHabitsEnabled()
  return (
    <Item>
      <ItemHead
        title="Habits"
        desc="Track daily and weekly habits and their streaks."
        action={
          <Switch
            checked={enabled !== false}
            disabled={enabled === undefined || setEnabled.isPending}
            onChange={on => setEnabled.mutate(on)}
            label="Habits"
          />
        }
      />
      {setEnabled.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p>}
    </Item>
  )
}
