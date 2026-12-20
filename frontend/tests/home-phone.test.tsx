import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import { Home } from '../src/features/home/Home';
import styles from '../src/features/home/Home.module.css';
import { phoneBlock, stylesheet } from './module-css';

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => () => undefined }));
afterEach(cleanup);

it('applies the phone status rule to the rendered Home status', () => {
  const css = phoneBlock(stylesheet('../src/features/home/Home.module.css'));
  const rule = /\.header\s*>\s*\.statusText\s*\{([^}]*)\}/.exec(css);
  expect(rule).not.toBeNull();
  expect(rule?.[1]).toMatch(/position:\s*static\s*;/);
  expect(rule?.[1]).toMatch(/transform:\s*none\s*;/);
  expect(rule?.[1]).toMatch(/margin-left:\s*auto\s*;/);
  const { container } = render(<Home />);
  expect(container.querySelector(`.${styles.header} > .${styles.statusText}`)?.textContent).toMatch(/Hachi is (working|on watch)/);

});