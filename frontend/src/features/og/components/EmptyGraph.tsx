import { Icon } from '../../../components/icons/Icon';
import styles from './EmptyGraph.module.css';

interface EmptyGraphProps {
  reconnecting: boolean;
}

/** Shown in place of the graph when there are no nodes: disconnected, or an empty index. */
export function EmptyGraph({ reconnecting }: EmptyGraphProps) {
  return (
    <div className={styles.root}>
      <span className={styles.icon}>
        <Icon name="network" size={32} />
      </span>
      {reconnecting ? (
        <>
          <div className={styles.title}>Not connected</div>
          <div className={styles.body}>
            Connect to a running Hachi gateway. The .og graph will populate once the gateway is
            reachable.
          </div>
        </>
      ) : (
        <>
          <div className={styles.title}>Skill index is empty</div>
          <div className={styles.body}>
            The gateway is connected but no .og skills have been indexed yet. Run a task or trigger
            a skill index build to populate the graph.
          </div>
        </>
      )}
    </div>
  );
}
