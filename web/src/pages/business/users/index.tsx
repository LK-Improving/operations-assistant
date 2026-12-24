import React from 'react';
import { Users } from 'lucide-react';
import { BusinessTablePage } from '../components/BusinessTablePage';

export default function UsersManagementPage() {
  return <BusinessTablePage moduleKey="users" icon={Users} />;
}
