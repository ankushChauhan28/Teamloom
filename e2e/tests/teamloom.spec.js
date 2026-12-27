import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');
const COMPOSE_FILE = path.join(REPO_ROOT, 'docker-compose.e2e.yml');
const COMPOSE_PROJECT = 'teamloom-e2e';
const MAILPIT_URL = 'http://localhost:18025';

function uniqueId(prefix) {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

async function waitForMailpitMessage(request, recipientEmail, subjectIncludes) {
  let matchedDetail = null;
  await expect
    .poll(
      async () => {
        const res = await request.get(`${MAILPIT_URL}/api/v1/messages`);
        if (!res.ok()) return false;
        const data = await res.json();
        const messages = data.messages || [];
        const match = messages.find((m) => {
          const toList = (m.To || []).map((t) => (t.Address || '').toLowerCase());
          const subjectOk = !subjectIncludes || (m.Subject || '').includes(subjectIncludes);
          return toList.includes(recipientEmail.toLowerCase()) && subjectOk;
        });
        if (!match) return false;
        const detailRes = await request.get(`${MAILPIT_URL}/api/v1/message/${match.ID}`);
        if (!detailRes.ok()) return false;
        matchedDetail = await detailRes.json();
        return true;
      },
      {
        timeout: 20_000,
        intervals: [250, 500, 1000],
        message: `Expected email to ${recipientEmail} (${subjectIncludes || 'any'}) in Mailpit`,
      }
    )
    .toBe(true);

  return matchedDetail;
}

function extractLink(mailDetail, pathFragment) {
  const combined = `${mailDetail.Text || ''}\n${mailDetail.HTML || ''}`;
  const escaped = pathFragment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const regex = new RegExp(`https?://[^\\s"'<>]+${escaped}\\?token=[^\\s"'<>]+`);
  const match = combined.match(regex);
  if (!match) {
    throw new Error(`Could not find link containing ${pathFragment} in email body`);
  }
  return match[0];
}

function extractUserId(mailDetail) {
  const combined = `${mailDetail.Text || ''}\n${mailDetail.HTML || ''}`;
  const match = combined.match(/Employee User ID:\s*(?:<[^>]+>\s*)*(\d{10})/);
  if (!match) {
    throw new Error('Could not find 10-digit Employee User ID in invite email');
  }
  return match[1];
}

function runComposeExec(service, args) {
  return execFileSync(
    'docker',
    ['compose', '-p', COMPOSE_PROJECT, '-f', COMPOSE_FILE, 'exec', '-T', service, ...args],
    { cwd: REPO_ROOT, encoding: 'utf8' }
  );
}

async function signupAndVerifyAdmin(page, request, { companyName, fullName, email, password }) {
  await page.goto('/signup');
  await page.getByLabel(/company name/i).fill(companyName);
  await page.getByLabel(/full name/i).fill(fullName);
  await page.getByLabel(/email/i).fill(email);
  await page.locator('input[type="password"]').first().fill(password);
  await page.getByLabel(/confirm password/i).fill(password);
  await page.getByRole('button', { name: /create account|sign up/i }).click();

  await expect(page.getByRole('heading', { name: /check your email/i })).toBeVisible();

  const mail = await waitForMailpitMessage(request, email, 'Verify your email');
  const verifyUrl = extractLink(mail, '/verify-email');

  await page.goto(verifyUrl);
  await expect(page.getByRole('heading', { name: /email verified/i })).toBeVisible();
}

async function loginAsAdmin(page, email, password) {
  await page.goto('/login');
  await page.getByRole('tab', { name: /login as admin/i }).click();
  await page.getByLabel(/email/i).fill(email);
  await page.locator('input[type="password"]').fill(password);
  await page.getByRole('button', { name: /^login$/i }).click();
}

test('Flow 1: signup, verify email, login, pending billing page, and /admin/employees blocked', async ({
  page,
  request,
}) => {
  const id = uniqueId('flow1');
  const email = `${id}@example.com`;
  const password = 'Password123!';

  await signupAndVerifyAdmin(page, request, {
    companyName: `Company ${id}`,
    fullName: 'Flow One Admin',
    email,
    password,
  });

  await loginAsAdmin(page, email, password);

  await expect(page).toHaveURL(/\/billing$/);
  await expect(page.getByRole('heading', { name: /subscription activation pending/i })).toBeVisible();

  // Direct navigation to /admin/employees must stay blocked
  await page.goto('/admin/employees');
  await expect(page).toHaveURL(/\/billing$/);
  await expect(page.getByRole('heading', { name: /subscription activation pending/i })).toBeVisible();
});

test('Flow 2: manual CLI activation opens the app', async ({ page, request }) => {
  const id = uniqueId('flow2');
  const email = `${id}@example.com`;
  const password = 'Password123!';

  await signupAndVerifyAdmin(page, request, {
    companyName: `Company ${id}`,
    fullName: 'Flow Two Admin',
    email,
    password,
  });

  await loginAsAdmin(page, email, password);
  await expect(page).toHaveURL(/\/billing$/);

  runComposeExec('e2e_app', [
    'python',
    'scripts/activate_subscription.py',
    '--email',
    email,
    '--plan',
    'starter',
    '--cycle',
    'monthly',
    '--operator',
    'E2E Operator',
    '--reason',
    'Playwright Flow 2',
  ]);

  await page.reload();
  await expect(page).toHaveURL(/\/admin\/tasks$/);

  await page.getByRole('link', { name: /manage employees/i }).click();
  await expect(page).toHaveURL(/\/admin\/employees$/);
  await expect(page.getByRole('button', { name: /new employee/i })).toBeVisible();
});

test('Flow 3: admin creates employee, employee accepts invite and logs in with User ID', async ({
  page,
  request,
}) => {
  const id = uniqueId('flow3');
  const adminEmail = `admin-${id}@example.com`;
  const empEmail = `emp-${id}@example.com`;
  const password = 'Password123!';
  const empPassword = 'EmpPassword123!';

  await signupAndVerifyAdmin(page, request, {
    companyName: `Company ${id}`,
    fullName: 'Flow Three Admin',
    email: adminEmail,
    password,
  });

  runComposeExec('e2e_app', [
    'python',
    'scripts/activate_subscription.py',
    '--email',
    adminEmail,
    '--plan',
    'starter',
    '--cycle',
    'monthly',
    '--operator',
    'E2E Operator',
    '--reason',
    'Playwright Flow 3',
  ]);

  await loginAsAdmin(page, adminEmail, password);
  await expect(page).toHaveURL(/\/admin\/tasks$/);

  await page.goto('/admin/employees');
  await page.getByRole('button', { name: /new employee/i }).click();
  await page.getByLabel(/full name/i).fill('Invited Employee');
  await page.getByLabel(/email/i).fill(empEmail);
  await page.getByRole('button', { name: /create employee/i }).click();

  await expect(page.getByText(empEmail)).toBeVisible();

  const inviteMail = await waitForMailpitMessage(request, empEmail, 'Invitation to join Teamloom');
  const inviteUrl = extractLink(inviteMail, '/accept-invite');
  const userId = extractUserId(inviteMail);

  // Log out admin before accepting invite as employee
  await page.getByRole('button', { name: /user profile menu/i }).click();
  await page.getByRole('button', { name: /log out|logout|sign out/i }).click();

  await page.goto(inviteUrl);
  await page.locator('input[type="password"]').nth(0).fill(empPassword);
  await page.locator('input[type="password"]').nth(1).fill(empPassword);
  await page.getByRole('button', { name: /set password & activate account/i }).click();

  await expect(page.getByRole('heading', { name: /account activated/i })).toBeVisible();
  await page.getByRole('link', { name: /proceed to login/i }).click();

  await page.getByRole('tab', { name: /login as employee/i }).click();
  await page.getByLabel(/user id/i).fill(userId);
  await page.locator('input[type="password"]').fill(empPassword);
  await page.getByRole('button', { name: /^login$/i }).click();

  await expect(page).toHaveURL(/\/dashboard$/);
});

test('Flow 4: seat limit blocks add, revoke frees seat, re-invite is blocked at limit', async ({
  page,
  request,
}) => {
  const id = uniqueId('flow4');
  const adminEmail = `admin-${id}@example.com`;
  const emp1Email = `emp1-${id}@example.com`;
  const emp2Email = `emp2-${id}@example.com`;
  const password = 'Password123!';

  await signupAndVerifyAdmin(page, request, {
    companyName: `Company ${id}`,
    fullName: 'Flow Four Admin',
    email: adminEmail,
    password,
  });

  // Activate with custom 2-seat limit (1 admin + 1 employee) in E2E DB only
  runComposeExec('e2e_app', [
    'python',
    'scripts/activate_subscription.py',
    '--email',
    adminEmail,
    '--plan',
    'custom',
    '--cycle',
    'monthly',
    '--seats',
    '2',
    '--operator',
    'E2E Operator',
    '--reason',
    'Playwright Flow 4',
  ]);

  await loginAsAdmin(page, adminEmail, password);
  await expect(page).toHaveURL(/\/admin\/tasks$/);
  await page.goto('/admin/employees');

  // Add 1st employee -> fills 2/2 seats
  await page.getByRole('button', { name: /new employee/i }).click();
  await page.getByLabel(/full name/i).fill('Seat One');
  await page.getByLabel(/email/i).fill(emp1Email);
  await page.getByRole('button', { name: /create employee/i }).click();
  await expect(page.getByText(emp1Email)).toBeVisible();

  // Attempt 2nd employee at 2/2 -> blocked by seat limit
  await page.getByRole('button', { name: /new employee/i }).click();
  await page.getByLabel(/full name/i).fill('Seat Two');
  await page.getByLabel(/email/i).fill(emp2Email);
  await page.getByRole('button', { name: /create employee/i }).click();
  await expect(page.getByText(/seat limit reached/i).first()).toBeVisible();
  await page.getByRole('button', { name: /^cancel$/i }).click();

  // Revoke 1st employee -> frees a seat
  await page.getByRole('button', { name: /revoke invite/i }).first().click();
  await expect(page.getByText(/revoked/i).first()).toBeVisible();

  // Now adding 2nd employee succeeds -> 2/2 seats again
  await page.getByRole('button', { name: /new employee/i }).click();
  await page.getByLabel(/full name/i).fill('Seat Two');
  await page.getByLabel(/email/i).fill(emp2Email);
  await page.getByRole('button', { name: /create employee/i }).click();
  await expect(page.getByText(emp2Email)).toBeVisible();

  // Re-inviting revoked 1st employee at 2/2 -> blocked by seat limit
  await page.getByRole('button', { name: /show removed employees/i }).click();
  await page.getByRole('button', { name: /send a new invite/i }).first().click();
  await page.getByRole('button', { name: /send new invite/i }).click();
  await expect(page.getByText(/seat limit reached/i).first()).toBeVisible();
});
