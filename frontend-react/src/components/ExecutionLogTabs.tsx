import { NavLink } from 'react-router-dom'
import { useWorkspaceAccount } from './WorkspaceAccount'

export function ExecutionLogTabs() {
  const account = useWorkspaceAccount()
  if (account.role !== 'admin') return null
  return <nav className="workspace-tabs" aria-label="日志分类">
    {account.module_permissions.includes('logs') && <NavLink to="/logs" end>工单执行日志</NavLink>}
    <NavLink to="/logs/automation" end>工单自动化记录</NavLink>
  </nav>
}
