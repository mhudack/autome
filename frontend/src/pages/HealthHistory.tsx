import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { togglePillCls } from '../components/common/controls'
import { SECONDARY_PILL_CLS } from '../components/common/EmptyState'
import { COPY as DOCTOR_SUMMARY_COPY } from '../lib/doctorSummary'
import { BasicInfoSection } from '../components/health-history/BasicInfoSection'
import { FamilyHistorySection } from '../components/health-history/FamilyHistorySection'
import { PersonalConditionsSection } from '../components/health-history/PersonalConditionsSection'
import { QuestionnaireSection } from '../components/health-history/QuestionnaireSection'
import { HealthNotesSection } from '../components/health-history/HealthNotesSection'
import { MedicalDocumentsSection } from '../components/health-history/MedicalDocumentsSection'

// One of six. Ink fill for the one you're on, hairline outline for the rest —
// the same segmented control the range pills use. It was a Material segmented
// control before: a grey trough, white raised tab, drop shadow, sentence case.
function Tab({ active, onClick, children }: { active: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button onClick={onClick} className={togglePillCls(active)}>
      {children}
    </button>
  )
}

// Main Page Component
export default function HealthHistory() {
  const [activeTab, setActiveTab] = useState<'basic' | 'family' | 'personal' | 'questionnaire' | 'notes' | 'documents'>('basic')

  return (
    <div className="max-w-4xl mx-auto">
      {/* Header */}
      <div className="mb-6">
        <div className="flex items-center justify-between gap-3">
          <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Health History</h1>
          {/* One printable page to take to the doctor (HUD-40). */}
          <Link to="/summary/doctor" className={SECONDARY_PILL_CLS}>{DOCTOR_SUMMARY_COPY.entry}</Link>
        </div>
        <p className="text-neutral-500 dark:text-neutral-400">
          Your personal and family health information
        </p>
      </div>

      {/* One row, scrolling sideways on a narrow screen rather than wrapping */}
      <div className="flex gap-1.5 mb-6 overflow-x-auto">
        <Tab active={activeTab === 'basic'} onClick={() => setActiveTab('basic')}>
          Basic Info
        </Tab>
        <Tab active={activeTab === 'family'} onClick={() => setActiveTab('family')}>
          Family History
        </Tab>
        <Tab active={activeTab === 'personal'} onClick={() => setActiveTab('personal')}>
          Your Conditions
        </Tab>
        <Tab active={activeTab === 'questionnaire'} onClick={() => setActiveTab('questionnaire')}>
          Questionnaire
        </Tab>
        <Tab active={activeTab === 'notes'} onClick={() => setActiveTab('notes')}>
          Notes
        </Tab>
        <Tab active={activeTab === 'documents'} onClick={() => setActiveTab('documents')}>
          Documents
        </Tab>
      </div>

      {/* Each section brings its own module — one surface per idea */}
      {activeTab === 'basic' && <BasicInfoSection />}
      {activeTab === 'family' && <FamilyHistorySection />}
      {activeTab === 'personal' && <PersonalConditionsSection />}
      {activeTab === 'questionnaire' && <QuestionnaireSection />}
      {activeTab === 'notes' && <HealthNotesSection />}
      {activeTab === 'documents' && <MedicalDocumentsSection />}
    </div>
  )
}
