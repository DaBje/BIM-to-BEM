
require 'openstudio'
require 'json'
job = JSON.parse(File.read('/Users/db/Developer/BIM to BEM/IFC-samples/Simulation-runs/OpenStudio_BEM_zones_20261207-163828/openstudio_job.json', encoding: 'UTF-8'))
def norm(s)
  s.to_s.upcase.split.join(' ').sub(/ THERMAL ZONE\z/, '')
end

os_ep = (OpenStudio.energyPlusVersion rescue nil)
puts "NOTE: OpenStudio #{OpenStudio.openStudioLongVersion}, EnergyPlus #{os_ep}"
text = File.read(job['idf'], encoding: 'UTF-8')
m = text.match(/Version,\s*(\d+\.\d+)/i)
if os_ep && m && m[1] != os_ep.split('.')[0, 2].join('.')
  target = os_ep.split('.')[0, 2].join('.')
  puts "NOTE: model written for EnergyPlus #{m[1]}, OpenStudio uses #{target} - converted best effort."
  text = text.sub(m[0], m[0].sub(m[1], target))
end
File.write(job['idf_os'], text)

rt = OpenStudio::EnergyPlus::ReverseTranslator.new
om = rt.loadModel(OpenStudio::Path.new(job['idf_os']))
rt.errors.each { |e| puts "ERROR: #{e.logMessage}" }
if om.empty?
  puts 'ERROR: OpenStudio could not translate the IDF.'
  exit 1
end
model = om.get

if job['epw'] && File.exist?(job['epw'])
  OpenStudio::Model::WeatherFile.setWeatherFile(model, OpenStudio::EpwFile.new(OpenStudio::Path.new(job['epw'])))
end
n_dd = 0
if job['ddy'] && File.exist?(job['ddy'])
  ddy = OpenStudio::EnergyPlus.loadAndTranslateIdf(OpenStudio::Path.new(job['ddy']))
  unless ddy.empty?
    ddy.get.getDesignDays.each do |d|
      next unless d.nameString =~ /Htg 99\.6% Condns DB|Clg \.4% Condns DB=>MWB/
      d.clone(model)
      n_dd += 1
    end
  end
  puts "NOTE: #{n_dd} design day(s) from the .ddy file." if n_dd > 0
end
if n_dd == 0
  (job['design_days'] || []).each do |d|
    dd = OpenStudio::Model::DesignDay.new(model)
    dd.setName(d['name'])
    dd.setMonth(d['month'])
    dd.setDayOfMonth(21)
    dd.setDayType(d['day_type'])
    dd.setMaximumDryBulbTemperature(d['max_db'])
    dd.setDailyDryBulbTemperatureRange(d['range'])
    dd.setHumidityIndicatingType('Wetbulb')
    dd.setWetBulbOrDewPointAtMaximumDryBulb(d['wetbulb'])
    dd.setBarometricPressure(d['pressure'])
    dd.setWindSpeed(d['wind_speed'])
    dd.setWindDirection(d['wind_dir'])
    dd.setSolarModelIndicator('ASHRAEClearSky')
    dd.setSkyClearness(d['sky_clearness'])
    n_dd += 1
  end
  puts "NOTE: #{n_dd} design day(s) from the EPW design conditions." if n_dd > 0
end
puts 'NOTE: no design days - add them before autosizing HVAC.' if n_dd == 0

# Ready for HVAC: sizing on (needs design days), the year from the weather file
sc = model.getSimulationControl
if n_dd > 0
  sc.setDoZoneSizingCalculation(true)
  sc.setDoSystemSizingCalculation(true)
  sc.setDoPlantSizingCalculation(true)
end
sc.setRunSimulationforSizingPeriods(false)
sc.setRunSimulationforWeatherFileRunPeriods(true)

n_ideal = 0
job['zones'].each do |z|
  tz = model.getThermalZones.find do |t|
    norm(t.nameString) == norm(z['name']) || t.spaces.any? { |sp| norm(sp.nameString) == norm(z['name']) }
  end
  if tz.nil?
    puts "NOTE: zone #{z['name']} not found in the OpenStudio model."
    next
  end
  next if z['heating'].nil?
  if tz.thermostatSetpointDualSetpoint.empty?
    t = OpenStudio::Model::ThermostatSetpointDualSetpoint.new(model)
    t.setName("#{z['name']} Thermostat")
    h = OpenStudio::Model::ScheduleConstant.new(model)
    h.setName("#{z['name']} Heating Setpoint")
    h.setValue(z['heating'])
    c = OpenStudio::Model::ScheduleConstant.new(model)
    c.setName("#{z['name']} Cooling Setpoint")
    c.setValue(z['cooling'] || 60.0)
    t.setHeatingSetpointTemperatureSchedule(h)
    t.setCoolingSetpointTemperatureSchedule(c)
    tz.setThermostatSetpointDualSetpoint(t)
  end
  tz.setUseIdealAirLoads(true)
  n_ideal += 1
end
puts "NOTE: #{n_ideal} heated zone(s) start with ideal air loads - replace them with your HVAC."

# Not imported by the ReverseTranslator: ground temperatures and ventilation
ground = job['ground_temperatures']
if ground
  g = model.getSiteGroundTemperatureBuildingSurface
  g.setAllMonthlyTemperatures(ground)
  puts 'NOTE: ground temperatures from the EPW set.'
end
n_vent = 0
job['ventilation'].each do |v|
  tz = model.getThermalZones.find do |t|
    norm(t.nameString) == norm(v['zone']) || t.spaces.any? { |sp| norm(sp.nameString) == norm(v['zone']) }
  end
  next if tz.nil?
  zv = OpenStudio::Model::ZoneVentilationDesignFlowRate.new(model)
  zv.setName(v['name'])
  sch = model.getScheduleByName(v['schedule'])
  zv.setSchedule(sch.get) unless sch.empty?
  zv.setAirChangesperHour(v['ach'])          # also sets the method to AirChanges/Hour
  zv.setVentilationType(v['type'])
  zv.setMinimumIndoorTemperature(v['min_indoor']) if v['min_indoor']
  zv.setDeltaTemperature(v['delta']) if v['delta']
  zv.addToThermalZone(tz)
  n_vent += 1
end
puts "NOTE: #{n_vent} window ventilation object(s) (day/night) re-created." if n_vent > 0

job['outputs'].each do |v|
  next if model.getOutputVariables.any? { |o| o.variableName == v && o.reportingFrequency.downcase == 'hourly' }
  o = OpenStudio::Model::OutputVariable.new(v, model)
  o.setReportingFrequency('Hourly')
end
model.save(OpenStudio::Path.new(job['osm']), true)
puts 'NOTE: saved ' + job['osm']
