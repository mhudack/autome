import { Item, ItemHead } from './SettingsKit'
import { Switch } from '../common/Switch'
import { useSetupHidden } from '../../hooks/useSetupHidden'

/**
 * Settings → Dashboard → Show setup checklist (HUD-294). The "Get set up"
 * module at the top of the dashboard has a Hide setup link; this brings it
 * back. Stored per person, on the server. The module still goes away on its
 * own once every required step is done.
 */
export function SetupSection() {
  const [hidden, setHidden, loaded] = useSetupHidden()
  return (
    <Item>
      <ItemHead
        title="Show setup checklist"
        desc="The Get set up list at the top of the dashboard."
        action={
          <Switch checked={!hidden} disabled={!loaded} onChange={on => setHidden(!on)} label="Show setup checklist" />
        }
      />
    </Item>
  )
}
