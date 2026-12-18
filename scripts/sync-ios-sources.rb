#!/usr/bin/env ruby
# Make sure every Swift source on disk is actually compiled.
#
# Xcode does not compile a file because it is on disk; it compiles it because
# the .pbxproj lists it in a target's Sources build phase. Adding a source by
# hand and forgetting that step produces the worst possible failure: the build
# succeeds, the app ships, and the new code silently does not exist.
#
# Idempotent — files already in a Sources phase are left alone, and
# project.pbxproj is only rewritten when an entry or bridging header actually
# changes (preserving Xcode's incremental XCBuild graph cache).
require 'xcodeproj'

ROOT = File.expand_path('..', __dir__)
PROJECT = File.join(ROOT, 'frontend/ios/App/App.xcodeproj')
IOS = File.join(ROOT, 'frontend/ios/App')

# target name => directories whose *.swift belong to it, relative to ios/App.
SOURCES = {
  'App'        => %w[App],
  'FoodWidget' => %w[FoodWidget],
}.freeze

# Compiled alongside the Swift. Objective-C is here for exactly one reason —
# ObjCExceptionBarrier, which is the only way to catch an NSException from a
# Swift target. See its header.
EXTENSIONS = %w[swift m].freeze

# Swift cannot see an Objective-C header without this, so it is re-asserted
# here rather than trusted to survive edits.
BRIDGING_HEADER = { 'App' => 'App/App-Bridging-Header.h' }.freeze

proj = Xcodeproj::Project.open(PROJECT)
report = []
dirty = false

SOURCES.each do |target_name, dirs|
  target = proj.targets.find { |t| t.name == target_name }
  next unless target   # not every target exists in every checkout

  compiled = target.source_build_phase.files
                   .map { |f| f.file_ref && f.file_ref.real_path.to_s }.compact
  added = []

  dirs.each do |dir|
    full = File.join(IOS, dir)
    next unless Dir.exist?(full)

    group = proj.main_group.find_subpath(dir, true)
    if group.source_tree != 'SOURCE_ROOT'
      group.set_source_tree('SOURCE_ROOT')
      dirty = true
    end

    Dir[File.join(full, "*.{#{EXTENSIONS.join(',')}}")].sort.each do |path|
      next if compiled.include?(path)

      ref = group.files.find { |f| f.real_path.to_s == path } || group.new_reference(path)
      target.add_file_references([ref])
      added << File.basename(path)
      dirty = true
    end
  end

  report << if added.empty?
              "✓ #{target_name}: sources already complete"
            else
              "✓ #{target_name}: added #{added.join(', ')}"
            end

  if (header = BRIDGING_HEADER[target_name])
    changed = false
    target.build_configurations.each do |c|
      next if c.build_settings['SWIFT_OBJC_BRIDGING_HEADER'] == header

      c.build_settings['SWIFT_OBJC_BRIDGING_HEADER'] = header
      changed = true
      dirty = true
    end
    report << "✓ #{target_name}: bridging header #{changed ? 'set' : 'already set'} (#{header})"
  end
end

proj.save if dirty
puts report
