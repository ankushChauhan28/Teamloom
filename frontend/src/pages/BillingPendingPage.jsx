import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Clock, LogOut } from 'lucide-react';
import { AuthLayout } from '../components/layout/AuthLayout';
import { Button } from '../components/ui/Button';
import { useAuthStore } from '../store/authStore';

export function BillingPendingPage() {
  const { user, logout } = useAuthStore();
  const navigate = useNavigate();
  const [loggingOut, setLoggingOut] = useState(false);

  const isAdmin = user?.access_level === 1 || user?.role === 'ADMIN';

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      await logout();
      navigate('/login', { replace: true });
    } finally {
      setLoggingOut(false);
    }
  };

  return (
    <AuthLayout
      headerIcon={Clock}
      title={isAdmin ? 'Subscription Activation Pending' : 'Account Unavailable'}
      subtitle={
        isAdmin
          ? 'Your organization is awaiting subscription activation.'
          : 'Organization setup is incomplete.'
      }
    >
      {isAdmin ? (
        <div className="space-y-4">
          <p className="text-sm text-[var(--text-secondary)] leading-relaxed">
            Your company account has been created and your email is verified. Workspace access
            will be enabled once your subscription is activated.
          </p>
          <p className="text-xs text-[var(--text-muted)]">
            Online plan checkout is not enabled yet. Please contact support or your account
            operator to activate your organization.
          </p>
        </div>
      ) : (
        <p className="text-sm text-[var(--text-secondary)] leading-relaxed">
          Your organization&apos;s subscription is not active yet. Please contact your admin.
        </p>
      )}

      <div className="mt-6">
        <Button
          type="button"
          variant="secondary"
          className="w-full flex items-center justify-center gap-2"
          onClick={handleLogout}
          disabled={loggingOut}
        >
          <LogOut className="w-4 h-4" />
          <span>{loggingOut ? 'Signing out...' : 'Log out'}</span>
        </Button>
      </div>
    </AuthLayout>
  );
}

export default BillingPendingPage;
