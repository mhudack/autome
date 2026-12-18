#!/usr/bin/env ruby
# Pin the App + FoodWidget Release configurations to manual signing with the
# App Store distribution profiles generated via the App Store Connect API.
# This avoids `xcodebuild -allowProvisioningUpdates`, whose profile
# *regeneration* path authenticates via the (stale) Xcode GUI Apple ID account
# rather than the API key and fails.
#
# Leaves Debug untouched so local USB device runs still work, and only writes
# project.pbxproj when a setting actually drifted (preserving Xcode's
# incremental XCBuild graph cache). Idempotent.
require 'xcodeproj'

ROOT = File.expand_path('..', __dir__)
proj = Xcodeproj::Project.open(File.join(ROOT, 'frontend/ios/App/App.xcodeproj'))

PROFILES = {
  'App' => 'FullDNA AppStore',
  'FoodWidget' => 'FullDNA FoodWidget AppStore',
}.freeze

dirty = false

PROFILES.each do |target_name, profile_name|
  target = proj.targets.find { |t| t.name == target_name } or abort "#{target_name} not found"
  target.build_configurations.each do |c|
    next unless c.name == 'Release'

    bs = c.build_settings
    desired = {
      'CODE_SIGN_STYLE' => 'Manual',
      'CODE_SIGN_IDENTITY' => 'Apple Distribution',
      'DEVELOPMENT_TEAM' => ENV.fetch('APPLE_TEAM_ID'),
      'PROVISIONING_PROFILE_SPECIFIER' => profile_name,
    }
    desired.each do |k, v|
      next if bs[k] == v

      bs[k] = v
      dirty = true
    end
  end

  # Reflect manual style in the project attributes too.
  proj.root_object.attributes['TargetAttributes'] ||= {}
  attrs = proj.root_object.attributes['TargetAttributes'][target.uuid] || {}
  if attrs['ProvisioningStyle'] != 'Manual'
    proj.root_object.attributes['TargetAttributes'][target.uuid] =
      attrs.merge('ProvisioningStyle' => 'Manual')
    dirty = true
  end
end

if dirty
  proj.save
  puts "✓ Manual Release signing updated (App → '#{PROFILES['App']}', FoodWidget → '#{PROFILES['FoodWidget']}')"
else
  puts "✓ Manual Release signing already pinned (App → '#{PROFILES['App']}', FoodWidget → '#{PROFILES['FoodWidget']}')"
end
