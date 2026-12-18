#!/usr/bin/env ruby
# Adds (idempotently) the FoodWidget app-extension target to the iOS Xcode
# project: source files, Info.plist + entitlements, build settings, an App
# Group, a target dependency, and the "Embed App Extensions" copy phase so the
# widget ships inside Autome.app. Re-runnable: bails out if the target exists.
#
#   ruby scripts/add-widget-target.rb
require 'xcodeproj'

ROOT = File.expand_path('..', __dir__)
PROJECT = File.join(ROOT, 'frontend/ios/App/App.xcodeproj')
TEAM = ENV.fetch('APPLE_TEAM_ID', '')
WIDGET = 'FoodWidget'
BUNDLE_ID = ENV.fetch('IOS_WIDGET_BUNDLE_ID', 'com.example.autome.FoodWidget')

proj = Xcodeproj::Project.open(PROJECT)
app = proj.targets.find { |t| t.name == 'App' } or abort 'App target not found'

# Ensure the WidgetBridge plugin (lives in the App target, not the widget) is
# compiled into the app. Idempotent — runs every time, independent of the
# FoodWidget target check below.
unless app.source_build_phase.files_references.any? { |r| r.path == 'WidgetBridgePlugin.swift' }
  app_group = proj.main_group.find_subpath('App', false) or abort 'App group not found'
  bridge_ref = app_group.new_reference('WidgetBridgePlugin.swift')
  app.add_file_references([bridge_ref])
  proj.save
  puts '✓ Added WidgetBridgePlugin.swift to the App target'
end

if proj.targets.any? { |t| t.name == WIDGET }
  puts "✓ #{WIDGET} target already present — nothing else to do"
  exit 0
end

# 1. New app-extension target.
widget = proj.new_target(:app_extension, WIDGET, :ios, '15.0')

# 2. Source group + files (paths are relative to the project dir: frontend/ios/App).
group = proj.main_group.new_group(WIDGET, WIDGET)
%w[FoodWidgetModel.swift FoodWidget.swift].each do |f|
  ref = group.new_reference(f)
  widget.add_file_references([ref])
end
group.new_reference('Info.plist')
group.new_reference('FoodWidget.entitlements')

# 3. Build settings on both Debug & Release.
widget.build_configurations.each do |c|
  bs = c.build_settings
  bs['PRODUCT_BUNDLE_IDENTIFIER'] = BUNDLE_ID
  bs['PRODUCT_NAME'] = '$(TARGET_NAME)'
  bs['INFOPLIST_FILE'] = 'FoodWidget/Info.plist'
  bs['CODE_SIGN_ENTITLEMENTS'] = 'FoodWidget/FoodWidget.entitlements'
  bs['CODE_SIGN_STYLE'] = 'Automatic'
  bs['DEVELOPMENT_TEAM'] = TEAM
  bs['SWIFT_VERSION'] = '5.0'
  bs['IPHONEOS_DEPLOYMENT_TARGET'] = '15.0'
  bs['TARGETED_DEVICE_FAMILY'] = '1,2'
  bs['MARKETING_VERSION'] = '1.0'
  bs['CURRENT_PROJECT_VERSION'] = '1'
  bs['GENERATE_INFOPLIST_FILE'] = 'NO'
  bs['SKIP_INSTALL'] = 'YES'
  bs['SDKROOT'] = 'iphoneos'
  bs['CODE_SIGN_IDENTITY'] = 'iPhone Developer'
  bs['SWIFT_EMIT_LOC_STRINGS'] = 'YES'
  bs['LD_RUNPATH_SEARCH_PATHS'] = [
    '$(inherited)', '@executable_path/Frameworks', '@executable_path/../../Frameworks'
  ]
end

# 4. App depends on the widget and embeds it.
app.add_dependency(widget)
embed = app.new_copy_files_build_phase('Embed App Extensions')
embed.symbol_dst_subfolder_spec = :plug_ins
build_file = embed.add_file_reference(widget.product_reference)
build_file.settings = { 'ATTRIBUTES' => ['RemoveHeadersOnCopy'] }

# 5. Register team for the new target so automatic signing picks it up.
proj.root_object.attributes['TargetAttributes'] ||= {}
proj.root_object.attributes['TargetAttributes'][widget.uuid] = {
  'CreatedOnToolsVersion' => '15.0', 'ProvisioningStyle' => 'Automatic'
}

proj.save
puts "✓ Added #{WIDGET} target (#{BUNDLE_ID}), embedded in App, App Group group.com.example.autome"
