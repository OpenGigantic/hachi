import styles from './PageHeader.module.css';

export interface PageHeaderProps {
  title: string;
  /** One sentence on what the page is for. */
  intro?: string;
}

/** The title at the top of a page, with what the page is for. */
export function PageHeader({ title, intro }: PageHeaderProps) {
  return (
    <header className={styles.header}>
      <h1 className={styles.title}>{title}</h1>
      {intro && <p className={styles.intro}>{intro}</p>}
    </header>
  );
}
